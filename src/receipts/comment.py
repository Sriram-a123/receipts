"""Step 9.3 and 9.7: the one comment, laid out as page 02's "The comment, in full" (no AI).

WHAT this file does
    `render(run, context)` turns a run's results into the comment:
      a header naming the new and the old code;
      "In short", one line summing up all four parts;
      any warning: the pull request changes the checks' own files, the shared
        test setup or the test settings; or it comes from someone who cannot
        write to the repository;
      four numbered parts: Tests for this change (steps 6 and 7), Existing tests
        (steps 3 and 4, with the record of misses from step 10), Failures
        (step 5), Release note (step 8); when a failure was caused by the
        change, Failures comes first;
      a footer: the AI's cost, how long the checks and the comment took, the
        team's record, how to switch parts off and how to object.
    When nothing needs attention it is the four-line form instead.
    Numbers link to the step of the run that produced them, when the links are
    known (the publisher reads them from GitHub's own record of the run).

WHY it exists
    One comment is all a developer sees. The order puts what a reviewer needs
    most first; every number can be followed to the command behind it.

WHY this particular way (page 02, 9.3: "made harmless first")
    - Everything shown comes from files that code under the pull request's
      control could have touched, or from the AI. So every piece of text goes
      through one of two doors: `code()` puts it inside a code span (nothing
      renders there: no link, no mention, no picture); `prose()` makes running
      text harmless: links and pictures removed, markdown escaped, mentions
      ("@name") and references ("#123") defused so nobody is notified.
      Longer AI text goes inside a code box (`fenced`).
    - Every count shown is an int read from the files, never text.

EXAMPLE
    body = render(run, Context(run_url="https://github.com/o/r/actions/runs/1", head_sha="3f9c2ab..."))
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

MARKER = "<!-- receipts:comment -->"
MAX_NOT_CAUGHT_SHOWN = 3  # page 02, step 6: "at most three such bugs are shown"
# GitHub refuses a longer comment ("Body is too long (maximum is 65536 characters)"). Everything is shown, in the
# order of importance; whatever does not fit is cut at a line by fit_to_github, and the full text goes to the
# run's summary (receipts publish), so a large result never means no comment at all.
GITHUB_COMMENT_LIMIT = 65_536
PARTS_TO_OBJECT = (
    "tests",
    "existing",
    "failures",
    "note",
    "question",
)  # the words of "/receipts wrong <part>"

VERDICT_WORDS = {
    "caused": "Caused by this change",
    "caused: cannot start": "Caused by this change: the tests cannot start",
    "caused: test order": "Caused by this change (test order)",
    "already failing": "Already failing before this change",
    "environment": "The environment, not the code",
    "flaky, known": "Flaky, and known before this change",
    "flaky, not linked": "Flaky, not linked to the changed lines",
    "flaky, may be new": "Flaky, and may be new: worth a look",
    "undetermined": "Undetermined: the evidence is shown as it is",
}
# Page 02, 5.2: "What each verdict asks of the developer".
ACTIONS = {
    "caused": "Fix it.",
    "caused: cannot start": "Fix it.",
    "caused: test order": "Fix it.",
    "flaky, may be new": "Worth a look.",
    "undetermined": "Look at the evidence.",
}
NOTHING_TO_DO = "Nothing to do in this pull request."
URGENT = ["caused: cannot start", "caused: test order", "caused", "undetermined", "flaky, may be new"]
EXPLANATION_LABELS = {
    "supported": "supported by a probe",
    "not supported": "not supported: its two calls did not come out as predicted",
    "no probe possible": "no probe possible",
    "cautious": "a cautious reading, not a cause",
}


@dataclass
class Context:
    """What the publisher knows besides the run's files: links, times, the record, the author."""

    run_url: str
    head_sha: str
    links: dict[str, str] = field(default_factory=dict)  # step key -> link to that step's log
    seen: dict[str, int] = field(default_factory=dict)  # failure skeleton -> other pull requests this week
    ledger: list[dict[str, Any]] = field(default_factory=list)  # step 10's record of the last 50 merges
    checks_seconds: int | None = None  # from the start of the run to the end of the checks without AI
    comment_seconds: int | None = None  # from the start of the run to this comment
    author_can_write: bool | None = None
    test_settings_file: str | None = None  # pytest's settings file, as pytest reported it in step 4


# ----------------------------------------------------------------------------- the two doors


_URL = re.compile(r"(?:\b(?:https?|ftp)://|\bwww\.)\S+", re.IGNORECASE)
_MARKDOWN = re.compile(r"([\\`*_\[\]<>|~])")


def prose(text: Any, limit: int = 200) -> str:
    """Running text from a run's files or from the AI, made harmless: no link, picture, mention or reference."""
    text = str(text).replace("\r", " ").replace("\n", " ")
    text = text if len(text) <= limit else text[: limit - 1] + "…"
    text = _URL.sub("(link removed)", text)
    text = _MARKDOWN.sub(r"\\\1", text)  # no markdown: no link or picture syntax, no html, no table breaks
    text = re.sub(r"@(?=\w)", "@\u200b", text)  # a zero-width space: GitHub notifies nobody
    text = re.sub(r"#(?=\d)", "#\u200b", text)  # and links no issue or pull request
    return re.sub(r"\b(GH)-(?=\d)", "\\1\u200b-", text, flags=re.IGNORECASE)


def code(text: Any, limit: int = 160) -> str:
    """A name or a line of code, shown inside a code span: nothing in it renders, links or notifies."""
    text = str(text).replace("\r", " ").replace("\n", " ").replace("`", "'").strip()
    text = text if len(text) <= limit else text[: limit - 1] + "…"
    return f"`{text}`" if text else "``"


def fenced(text: Any, language: str = "", limit: int = 3000) -> str:
    """Longer text the AI wrote, inside a code box whose fence is longer than any backtick run in it."""
    text = str(text).replace("\r", "")
    text = text if len(text) <= limit else text[: limit - 1] + "…"
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def duration(seconds: Any) -> str:
    if seconds is None:
        return "an unknown time"
    minutes, rest = divmod(_int(seconds), 60)
    return f"{minutes} minutes {rest} seconds" if minutes else f"{rest} seconds"


def _link(text: str, key: str, links: dict[str, str]) -> str:
    """A number that links to the step of the run that produced it (only GitHub's own run links are used)."""
    url = links.get(key, "")
    return f"[{text}]({url})" if url.startswith("https://github.com/") else text


# ----------------------------------------------------------------------------- reading the results


def _verdicts(run: Any) -> Counter:
    return Counter(str(f.get("verdict", "undetermined")) for f in run.investigation)


def _caused(run: Any) -> int:
    return sum(n for verdict, n in _verdicts(run).items() if verdict.startswith("caused"))


def _writing(run: Any) -> dict[str, Any]:
    return ((run.think or {}).get("writing") or {}) if run.think else {}


def _note(run: Any) -> dict[str, Any]:
    return ((run.think or {}).get("note") or {}) if run.think else {}


def _flagged_files(run: Any, context: Context) -> list[str]:
    """Changed files that steer the checks themselves (page 02, "Pull requests from outside contributors")."""
    flagged = []
    for item in run.choice.get("changed_files", []):
        path = str(item.get("path", ""))
        if path.startswith(".github/"):
            flagged.append(f"{code(path)} (the checks' own files)")
        elif item.get("kind") == "shared_setup":
            flagged.append(f"{code(path)} (shared test setup)")
        elif context.test_settings_file and path == context.test_settings_file:
            flagged.append(f"{code(path)} (the test settings)")
    return flagged


def needs_attention(run: Any, context: Context) -> bool:
    """Anything a reviewer should read: otherwise the comment is the four-line form (page 02, 9.5)."""
    urgent = any(v in ACTIONS for v in _verdicts(run))
    misses = any(m.get("miss") for m in run.misses)
    measure = run.measure or {}
    gaps = any(g.get("kind") == "no test runs this line" or g.get("outcome") == "not caught"
               for g in measure.get("gaps", []))  # fmt: skip
    writing = _writing(run)
    note = _note(run)
    note_needs = note.get("status") in ("drafted", "failed checks") or (
        note.get("status") == "checked existing"
        and any(c.get("status") != "fine" for c in note.get("checks", []))
    )
    return bool(urgent or misses or gaps or writing.get("kept") or writing.get("questions") or note_needs
                or _flagged_files(run, context) or run.choice.get("everything"))  # fmt: skip


# ----------------------------------------------------------------------------- the parts


def _in_short(run: Any, context: Context) -> str:
    total = run.full.total if run.full else run.choice.get("total_tests_in_map")
    chosen = run.chosen
    if run.choice.get("everything"):
        ran = f"all {chosen.total:,} existing tests ran"
    elif total:
        ran = f"{chosen.total:,} of {_int(total):,} existing tests ran"
    else:
        ran = f"{chosen.total:,} chosen existing tests ran"
    # Skipped tests are counted too, so the numbers add up: on 30 Nov 2026 "All 4,842 existing tests ran: 4,766
    # passed, 2 failed" left 74 skipped tests unsaid.
    skipped = f", {chosen.skipped:,} skipped" if chosen.skipped else ""
    if chosen.failed == 0:
        sentences = [f"{ran}: {chosen.passed:,} passed{skipped}" if skipped else f"{ran}: all passed"]
    else:
        caused = _caused(run)
        tail = f", {caused} caused by this change" if caused else ", none caused by this change"
        sentences = [f"{ran}: {chosen.passed:,} passed, {chosen.failed:,} failed{skipped}{tail}"]
    writing = _writing(run)
    if writing.get("kept"):
        sentences.append(f"{len(writing['kept'])} new test(s) are proposed")
    note = _note(run)
    if note.get("status") == "drafted":
        sentences.append(f"a release note is drafted (type: {prose(note.get('type', ''), 40)})")
    elif note.get("status") == "checked existing":
        fine = all(c.get("status") == "fine" for c in note.get("checks", []))
        sentences.append("your release note matches the change" if fine else "your release note has problems")
    elif note.get("status") == "not needed":
        sentences.append("no release note is needed")
    interface = (run.think or {}).get("interface") if run.think else None
    if interface is not None and not (run.think or {}).get("interface_error"):
        changed = sum(len(interface.get(k, [])) for k in ("added", "removed", "reshaped"))
        sentences.append("the public interface is unchanged" if not changed else
                         f"the public interface changed: {changed} name(s) added, removed or reshaped")  # fmt: skip
    return ". ".join(sentence[0].upper() + sentence[1:] for sentence in sentences) + "."


def _tests_part(run: Any, context: Context) -> list[str]:
    measure = run.measure or {}
    writing = _writing(run)
    lines: list[str] = []
    if measure.get("switched_off"):
        return ["Not measured: switched off in the settings."]
    own = measure.get("own_tests", [])
    if measure:
        grade = prose(measure.get("grade", ""), 400)
        lines.append(f"**Grade:** {_link(grade, 'measure', context.links) if grade else 'not measured'}.")
    if writing.get("status") == "ran":
        kept = writing.get("kept", [])
        if kept and not own:
            lines.append("This pull request adds no tests, so Receipts wrote some. Each one below earned its place"
                         " by a run.")  # fmt: skip
        rows = writing.get("table", [])
        if rows:
            lines += ["", "What this change does, proven by a test (before, after):", "",
                      "| Before | After | Said in the pull request? | Test |", "|---|---|---|---|"]  # fmt: skip
            for row in rows:
                said = f'Yes: "{prose(row.get("sentence", ""), 160)}"' if row.get("said") else "**No**"
                lines.append(f"| {prose(row.get('before'), 160)} | {prose(row.get('after'), 160)} | {said} |"
                             f" {code(row.get('test'), 80)} |")  # fmt: skip
        guards = [k for k in kept if k.get("receipt") == "guard"]
        if guards:
            heading = (
                "Guards added (they pass before and after, and catch a planted bug no existing test caught):"
            )
            lines += ["", heading, "", "| Test | The planted bug it catches |", "|---|---|"]
            for test in guards:
                catches = "; ".join(
                    f"{code(c.get('path'), 80)} line {_int(c.get('line'))}: {code(c.get('before'), 80)} turned"
                    f" into {code(c.get('after'), 80)}" for c in test.get("catches", [])[:2]
                ) or "a planted bug"  # fmt: skip
                lines.append(f"| {code(test.get('test'), 80)} | {catches} |")
        planted = writing.get("planted") or {}
        changed_lines = sum(len(f.get("added_lines", [])) for f in run.choice.get("changed_files", [])
                            if f.get("kind") == "code")  # fmt: skip
        if planted.get("total"):
            counts = (f"Planted bugs on the {changed_lines} changed lines: {_int(planted['total'])} planted,"
                      f" {_int(planted.get('before'))} caught by the existing tests,"
                      f" {_int(planted.get('after'))} of {_int(planted['total'])} caught with these tests.")  # fmt: skip
            lines += ["", counts]
        reasons = Counter(prose(d.get("reason", ""), 160) for d in writing.get("dropped", []))
        dropped = "; ".join(f"{n} {reason}" for reason, n in reasons.most_common(5))
        lines.append(f"Written {_int(writing.get('written'))}, kept {len(kept)}." + (f" Dropped: {dropped}." if dropped
                     else "") + ("" if kept else " No written test met the bar."))  # fmt: skip
        for test in kept[:8]:
            lines.append(f"- {code(test.get('test'), 80)}: {prose(test.get('pins_down', ''), 240)}")
        for question in writing.get("questions", [])[:3]:
            lines.append(f"- **Question:** {prose(question, 400)}")
        if writing.get("patch"):
            lines += ["", f"The {len(kept)} test(s) follow here, ready to apply. Nothing is committed for you.", "",
                      "<details><summary>The kept tests, as a patch</summary>", "",
                      fenced(writing["patch"], "diff", limit=12000), "", "</details>"]  # fmt: skip
    elif run.think is not None:
        reason = prose(
            writing.get("reason") or (run.think or {}).get("reason") or "the AI steps did not run", 300
        )
        # The reason starts a sentence of its own after "Written tests: none.", so its first letter is a capital.
        sentence = reason.rstrip(".")
        lines.append(f"Written tests: none. {sentence[:1].upper()}{sentence[1:]}.")
    gaps = measure.get("gaps", [])
    # Step 6 found these gaps before any test was written. What the kept tests have closed since is left out: a
    # planted bug one of them catches, a changed line one of them runs.
    kept_tests = writing.get("kept") or []
    caught_since = {(c.get("path"), c.get("line"), str(c.get("before", "")).strip())
                    for test in kept_tests for c in test.get("catches", [])}  # fmt: skip
    run_since = {(g.get("path"), g.get("line")) for g in writing.get("lines_now_run", [])}
    not_caught = [
        g for g in gaps
        if g.get("kind") == "planted bug not caught" and g.get("outcome") == "not caught"
        and (g.get("path"), g.get("line"), str(g.get("before", "")).strip()) not in caught_since
    ]  # fmt: skip
    for gap in not_caught[:MAX_NOT_CAUGHT_SHOWN]:
        lines.append(f"- Not caught: line {_int(gap.get('line'))} of {code(gap.get('path'), 100)}:"
                     f" {code(gap.get('before'), 100)} turned into {code(gap.get('after'), 100)}, and no test"
                     f" noticed.")  # fmt: skip
    if len(not_caught) > MAX_NOT_CAUGHT_SHOWN:
        more = len(not_caught) - MAX_NOT_CAUGHT_SHOWN
        lines.append(f"- … and {more} more planted {'bug' if more == 1 else 'bugs'} no test caught.")
    unrun: dict[str, list[int]] = {}
    for gap in gaps:
        if (
            gap.get("kind") == "no test runs this line"
            and (gap.get("path"), gap.get("line")) not in run_since
        ):
            unrun.setdefault(str(gap.get("path", "")), []).append(_int(gap.get("line")))
    start = "Even with these tests, no test runs" if kept_tests else "No test runs"
    for path, numbers in sorted(unrun.items()):
        shown = ", ".join(str(n) for n in numbers[:12]) + (" …" if len(numbers) > 12 else "")
        lines.append(f"- {start} these changed lines of {code(path, 100)}: {shown}.")
    if measure.get("sampled"):
        lines.append("- The planted bugs were sampled: a limit on their number or their time was reached.")
    return lines or ["Nothing to measure: no line of the project's own code changed."]


def _reason_kind(reason: str) -> str:
    if reason.startswith("runs ") and "::" in reason:
        return "function:" + reason[len("runs ") :]
    if reason.startswith("runs code in "):
        return "file"
    if reason.startswith("changed test file"):
        return "test file"
    if " is shared test setup" in reason or " is a data file" in reason:
        return "folder"
    if reason.startswith("failed on the main code"):
        return "always: failed"
    if reason.startswith("always run: runs none"):
        return "always: unmapped"
    if reason.startswith("on the project's always-run list"):
        return "always: listed"
    return "other"


def _owner_of(test: str, targets: dict[str, list[str]]) -> str:
    """The first reason of the most specific target that covers this test."""
    best, reasons = "", []
    for target, why in targets.items():
        covers = test == target or test.startswith((target + "[", target + "::", target.rstrip("/") + "/"))
        if covers and len(target) > len(best):
            best, reasons = target, why
    return reasons[0] if reasons else ""


def _existing_part(run: Any, context: Context) -> list[str]:
    choice = run.choice
    chosen = run.chosen
    links = context.links
    total = run.full.total if run.full else choice.get("total_tests_in_map")
    lines: list[str] = []
    if choice.get("everything"):
        reasons = (
            "; ".join(prose(r, 200) for r in choice.get("reasons_for_everything", []))
            or "a change that can affect anything"
        )
        lines.append(f"Every test ran ({_link(f'{chosen.total:,}', 'run', links)}), because: {reasons}.")
    else:
        share = f" ({chosen.total / _int(total):.1%})" if total else ""
        took = run.timings.get("chosen_seconds")
        ran = _link(f"{chosen.total:,}", "run", links)
        line = (f"Ran {ran} of {_int(total):,}{share}" if total else f"Ran {ran} chosen tests") + (
            f" in {duration(took)}." if took is not None else ".")  # fmt: skip
        full_seconds = run.timings.get("full_seconds") or choice.get("full_seconds_on_main")
        if full_seconds:
            line += f" A full run takes about {duration(full_seconds)}."
        lines.append(line)
        kinds: Counter = Counter()
        targets = choice.get("targets", {})
        for test in chosen.all_tests:
            kinds[_reason_kind(_owner_of(test, targets))] += 1
        for kind, count in sorted(kinds.items()):
            if kind.startswith("function:"):
                lines.append(f"- {count:,} ran the changed {code(kind[len('function:'):], 120)} when last recorded"
                             f" on the main code.")  # fmt: skip
        if kinds["file"]:
            lines.append(f"- {kinds['file']:,} run code in a changed file, or in a file that uses it.")
        if kinds["test file"] or kinds["folder"]:
            lines.append(f"- {kinds['test file'] + kinds['folder']:,} are in changed test files or next to changed"
                         f" test setup or data.")  # fmt: skip
        always = kinds["always: failed"] + kinds["always: unmapped"] + kinds["always: listed"]
        if always:
            runs = f"the last {_int(choice['history_runs'])}" if choice.get("history_runs") else "recent"
            lines.append(f"- {always:,} always run: {kinds['always: failed']:,} failed on the main code in {runs}"
                         f" full runs, {kinds['always: unmapped']:,} have no entry in the map yet,"
                         f" {kinds['always: listed']:,} are on the project's always-run list.")  # fmt: skip
        since = choice.get("changed_since_map") or []
        if since:
            names = ", ".join(code(path, 100) for path in since[:5]) + (" …" if len(since) > 5 else "")
            lines.append(f"- The test map was made on an older main commit, so {len(since)} file(s) changed on the"
                         f" main code since then count as changed too, and their tests ran: {names}. This pull"
                         " request is not judged on them.")  # fmt: skip
        if total:
            rest = max(0, _int(total) - chosen.total)
            after = (
                "They also ran in the trial run, below." if run.full else "They run in full after the merge."
            )
            lines.append(f"- Not run here: {rest:,} tests that never enter the changed code. {after}")
    if run.full is not None and not choice.get("everything"):
        confirmed = [m for m in run.misses if m.get("miss")]
        left_out_failed = [m for m in run.misses]
        trial = _link(f"{run.full.total:,}", "trial", links)
        if not left_out_failed:
            lines.append(f"- Trial period: every test also ran ({trial}). No test that was left out failed.")
        elif not confirmed:
            lines.append(f"- Trial period: every test also ran ({trial}). {len(left_out_failed)} left-out test(s)"
                         " failed, but none is a miss: each passed when run again, or fails on the old code too.")  # fmt: skip
        else:
            names = ", ".join(code(m.get("test"), 120) for m in confirmed[:5])
            lines.append(f"- **Trial period: {len(confirmed)} miss(es).** Left out by the choice, yet broken by this"
                         f" change (fails again on the new code, passes on the old): {names}. The choice widens by"
                         " itself after a miss.")  # fmt: skip
    merged = _merged(context)
    if merged:
        missed = sum(len(e.get("trial_misses", [])) + len(e.get("after_merge_misses", [])) for e in merged)
        lines.append(f"- Record so far: in the last {len(merged)} merged pull request(s), the full run failed"
                     f" {missed} test(s) that the choice had skipped.")  # fmt: skip
    return lines


def _first_line(text: Any) -> str:
    return next((line.strip() for line in str(text).splitlines() if line.strip()), "")


def failure_groups(investigation: list[dict[str, Any]]) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """Failures grouped by (verdict, error's first line), most urgent verdicts first."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for failure in investigation:
        key = (str(failure.get("verdict", "undetermined")), _first_line(failure.get("failure", "")))
        groups.setdefault(key, []).append(failure)
    ordered = sorted(groups.items(), key=lambda item: (URGENT.index(item[0][0]) if item[0][0] in URGENT
                                                       else len(URGENT), -len(item[1])))  # fmt: skip
    return [(verdict, error, members) for (verdict, error), members in ordered]


def _evidence_line(evidence: dict[str, Any], seen: int) -> str:
    parts = []
    new, old = evidence.get("new_reruns_passed"), evidence.get("old_runs_passed")
    if new:
        parts.append(f"passed {sum(1 for x in new if x)} of {len(new)} reruns on the new code")
    if old:
        parts.append(f"{sum(1 for x in old if x)} of {len(old)} on the old code")
    if "ran_changed_line" in evidence:
        parts.append(
            "runs the changed code" if evidence["ran_changed_line"] else "runs none of the changed lines"
        )
    if evidence.get("failed_on_main_runs"):
        out_of = (
            f" of the last {_int(evidence['history_runs'])}" if evidence.get("history_runs") else " recent"
        )
        parts.append(f"failed in {_int(evidence['failed_on_main_runs'])}{out_of} full runs on the main code")
    if seen:
        parts.append(f"and on {seen} other pull request(s) this week")
    if evidence.get("environment"):
        parts.append(f"named problem: {prose(evidence['environment'], 80)}")
    if evidence.get("grouped_with"):
        parts.append("same error as the investigated tests of its group")
    return "; ".join(parts)


def _place(edit: dict[str, Any]) -> str:
    """Where an edit is: its new lines, or, for lines that were only removed, the old lines it removed."""
    path = code(edit.get("path", ""), 100)
    new, old = edit.get("new_lines") or [0, 0], edit.get("old_lines") or [0, 0]
    if _int(new[1]) < _int(new[0]):
        return f"{path} lines {_int(old[0])}-{_int(old[1])} of the old code, removed"
    if _int(new[0]) == _int(new[1]):
        return f"{path} line {_int(new[0])}"
    return f"{path} lines {_int(new[0])}-{_int(new[1])}"


def _failure_extras(failure: dict[str, Any], run: Any) -> list[str]:
    extras = []
    check = (failure.get("evidence") or {}).get("order_check")
    if check and check.get("status") == "not checked":
        extras.append(f"order check: not checked ({prose(check.get('reason', ''), 160)})")
    elif check and check.get("order_dependent"):
        extras.append("passes alone, but fails after the tests that ran before it in its lane (3 of 3), and that"
                      " order passes on the old code (3 of 3)")  # fmt: skip
    elif (
        check
        and all(check.get("failed_in_order_new") or [False])
        and all(check.get("failed_in_order_old") or [False])
    ):
        extras.append("passes alone, but fails after the tests that ran before it in its lane, on the new code and"
                      " on the old code alike (3 of 3 each)")  # fmt: skip
    if failure.get("polluter"):
        extras.append(f"the earlier test that leaves something behind: {code(failure['polluter'], 160)}")
    edit = failure.get("exact_edit") or {}
    if edit.get("edits"):
        places = ", ".join(_place(e) for e in edit["edits"][:3])
        if edit.get("only_edit"):
            extras.append(f"the exact edit: {places}, the only edit of this pull request")
        else:
            commit = f" in commit {code(str(edit['commit'])[:7])}" if edit.get("commit") else ""
            extras.append(f"the exact edit{commit}: {places} (found in {_int(edit.get('runs'))} runs)")
    elif edit.get("status") == "the whole pull request":
        extras.append(f"the exact edit: not narrowed down ({prose(edit.get('reason', ''), 120)}), so it is the"
                      " whole change")  # fmt: skip
    elif edit.get("status") == "outside these edits":
        extras.append("the exact edit: none of the edits to the project's code; the test fails even with all of"
                      " them switched off, so the cause is in the pull request's other files (its tests, their"
                      " setup or data)")  # fmt: skip
    elif edit.get("status") == "not searched":
        extras.append(f"the exact edit: not searched ({prose(edit.get('reason', ''), 120)})")
    if failure.get("packages_moved"):
        extras.append(prose(failure["packages_moved"], 400))
    explanations = (run.think or {}).get("explanations", []) if run.think else []
    explanation = next((e for e in explanations if e.get("test") == failure.get("test")), None)
    if explanation and explanation.get("status") in EXPLANATION_LABELS:
        suspect = (
            f" Suspect: {code(explanation.get('suspect', ''), 120)}." if explanation.get("suspect") else ""
        )
        extras.append(f"why ({EXPLANATION_LABELS[explanation['status']]}): {prose(explanation.get('cause', ''), 400)}"
                      f"{suspect}")  # fmt: skip
    return extras


def _failures_part(run: Any, context: Context) -> list[str]:
    if run.investigation_switched_off:
        return ["Not checked: switched off in the settings."]
    if not run.investigation:
        return (
            ["None."]
            if run.chosen.failed == 0
            else [f"{run.chosen.failed} failed; the evidence is in the run."]
        )
    verdicts = _verdicts(run)
    summary = "; ".join(f"{n} {VERDICT_WORDS.get(v, 'undetermined').split(':')[0].lower()}" for v, n in
                        sorted(verdicts.items(), key=lambda kv: URGENT.index(kv[0]) if kv[0] in URGENT else 99))  # fmt: skip
    lines = [f"{len(run.investigation)} failure(s): {summary}.", ""]
    from receipts.verdicts import failure_signature

    for verdict, error, members in failure_groups(run.investigation):
        words = VERDICT_WORDS.get(verdict, "Undetermined")
        link = _link(words, "investigate", context.links)
        if len(members) == 1:
            lines.append(f"- {code(members[0].get('test'), 180)}: **{link}**")
        else:
            examples = ", ".join(code(m.get("test"), 120) for m in members[:3])
            lines.append(f"- **{link}**: {len(members):,} tests with one error, for example {examples}")
        if error:
            lines.append(f"  - error: {code(error, 240)}")
        investigated = next(
            (m for m in members if (m.get("evidence") or {}).get("new_reruns_passed")), members[0]
        )
        seen = context.seen.get(failure_signature(str(investigated.get("failure", ""))), 0)
        details = _evidence_line(investigated.get("evidence") or {}, seen)
        if details:
            lines.append(f"  - {details}")
        lines += [f"  - {extra}" for extra in _failure_extras(investigated, run)]
        lines.append(f"  - {ACTIONS.get(verdict, NOTHING_TO_DO)}")
    return lines


def _note_part(run: Any) -> list[str]:
    think = run.think
    if think.get("status") == "not run":
        return [f"Not written: {prose(think.get('reason', ''), 300)}."]
    note = _note(run)
    status = note.get("status")
    interface = think.get("interface") or {}
    changes = {k: interface.get(k, []) for k in ("added", "removed", "reshaped")}
    count = sum(len(v) for v in changes.values())
    compared = ("Interface comparison: 0 public names added, removed or reshaped." if not count else
                "Interface comparison: " + "; ".join(f"{k} {', '.join(code(n, 80) for n in v[:5])}"
                                                     for k, v in changes.items() if v) + ".")  # fmt: skip
    if think.get("interface_error"):
        compared = "Interface comparison: could not be made."
    lines: list[str] = []
    if status == "drafted":
        where = note.get("path") or note.get("file", "")
        lines += [f"Draft for {code(where, 120)}:", "", fenced(note.get("text", ""), "rst", 1500), ""]
        # The reason is the AI's own sentence and often ends with a full stop already: never two.
        reason = prose(note.get("type_reason", ""), 200).rstrip(". ")
        lines.append(f'Why "{prose(note.get("type", ""), 40)}": {reason}. {compared}')
        lines.append("Sources: " + ", ".join(prose(s, 40) for s in note.get("sources", [])) + ".")
        lines.append("Checked: accepted by the project's own tool; every name of the project's code in it exists;"
                     " no issue number in the text; every sentence backed by its source.")  # fmt: skip
        if note.get("cut"):
            lines.append(f"{len(note['cut'])} drafted sentence(s) were cut: the facts did not support them.")
    elif status == "checked existing":
        for check in note.get("checks", []):
            name = code(check.get("file", ""), 120)
            if check.get("status") == "fine":
                lines.append(f"- {name}: its type fits the rules, the names of the project's code in it exist, and"
                             " its text matches the change.")  # fmt: skip
            else:
                problems = "; ".join(prose(x, 200) for x in check.get("problems", []))
                lines.append(f"- {name}: {problems}")
        lines.append(compared)
    elif status == "not needed":
        lines.append(f"No note needed: {prose(note.get('reason', ''), 200)}.")
    elif status == "failed checks":
        problems = "; ".join(prose(x, 200) for x in note.get("problems", []))
        lines.append(f"A draft was written, but it failed the checks, so it is not shown: {problems}.")
    elif status in ("nothing supported", "refused"):
        reason = note.get("reason") or "the facts did not support any drafted sentence"
        lines.append(f"No note suggested: {prose(reason, 200)}.")
    elif status == "switched off":
        lines.append("Not written: switched off in the settings.")
    else:
        lines.append(f"Not written: {prose(note.get('reason', 'the AI step did not run'), 300)}.")
    return lines


def _warnings(run: Any, context: Context) -> list[str]:
    lines = []
    flagged = _flagged_files(run, context)
    if flagged:
        lines.append("**Note:** this pull request changes files that steer the checks themselves ("
                     + ", ".join(flagged[:6]) + "): the evidence below was produced with those changes.")  # fmt: skip
    if context.author_can_write is False:
        lines.append("**Note:** this pull request comes from someone who cannot write to this repository. The"
                     " evidence below was produced by code it controls, as with every automatic check; the AI"
                     " steps do not run for it.")  # fmt: skip
    return lines


def _merged(context: Context) -> list[dict[str, Any]]:
    """The ledger's entries for merged pull requests. A push straight to the main code is in the ledger too
    (step 1 records every commit), but it is no pull request, and is never counted as one."""
    return [e for e in context.ledger if isinstance(e, dict) and e.get("pull_request")]


def _scoreboard(context: Context) -> str:
    """Page 02, 10.4: the team's record over the last merges, from step 10's ledger."""
    ledger = _merged(context)
    if not ledger:
        return ""
    misses = sum(len(e.get("trial_misses", [])) + len(e.get("after_merge_misses", [])) for e in ledger)
    objections = Counter(o.get("part") for e in ledger for o in e.get("objections", []))
    suggested = sum(_int(e.get("tests_suggested")) for e in ledger)
    applied = sum(_int(e.get("tests_applied")) for e in ledger)
    notes = sum(1 for e in ledger if e.get("note_suggested"))
    notes_applied = sum(1 for e in ledger if e.get("note_applied"))
    cost = sum(float(e.get("ai_cost_usd") or 0) for e in ledger)
    return (f"The team's record over the last {len(ledger)} merged pull request(s): {misses} miss(es); {objections['failures']}"
            f" disputed verdict(s); {objections['question']} question(s) marked as false alarms; {applied} of"
            f" {suggested} suggested tests applied; {notes_applied} of {notes} suggested notes applied; AI cost"
            f" ${cost:.2f}.")  # fmt: skip


def _footer(run: Any, context: Context) -> str:
    parts = []
    if run.think is not None and run.think.get("real_calls"):
        parts.append(f"AI cost for this run: ${float(run.think.get('cost_usd') or 0):.2f}.")
    if context.checks_seconds is not None or context.comment_seconds is not None:
        times = []
        if context.checks_seconds is not None:
            times.append(f"Checks finished after {duration(context.checks_seconds)}")
        if context.comment_seconds is not None:
            times.append(f"this comment after {duration(context.comment_seconds)}")
        parts.append("; ".join(times) + ".")
    if context.links:
        parts.append("Each number above links to its command and output.")
    board = _scoreboard(context)
    if board:
        parts.append(board)
    parts.append("Parts can be switched off in `.github/receipts.toml`. Something wrong? Reply with one line:"
                 " `/receipts wrong <part>` (" + ", ".join(PARTS_TO_OBJECT) + "), and a few words.")  # fmt: skip
    parts.append("Receipts is in its trial period: it changes nothing for this project. Checked on Linux with one"
                 " version of Python; other systems are outside the first version.")  # fmt: skip
    if context.run_url.startswith("https://github.com/"):
        parts.append(f"[The run]({context.run_url}).")
    return "<sub>" + " ".join(parts) + "</sub>"


# ----------------------------------------------------------------------------- the whole comment


_FENCE = re.compile(r"^(`{3,})")


def fit_to_github(body: str, run_url: str) -> str:
    """The comment as GitHub accepts it: whole if it fits; otherwise cut after the last line that fits, with an
    open code box and open <details> closed, and a last line saying where the full text is."""
    if len(body) <= GITHUB_COMMENT_LIMIT:
        return body
    where = (
        f"[the run's summary]({run_url})"
        if run_url.startswith("https://github.com/")
        else "the run's summary"
    )
    note = (f"\n\n…the rest did not fit in one GitHub comment ({GITHUB_COMMENT_LIMIT:,} characters); the full text"
            f" is in {where}.\n")  # fmt: skip
    lines = body.splitlines(keepends=True)
    kept, closers, size, fence, details = 0, "", 0, "", 0
    for index, line in enumerate(lines):
        size += len(line)
        opening = _FENCE.match(line.strip())
        if fence and line.strip().startswith(fence) and set(line.strip()) == {"`"}:
            fence = ""  # the box's closing fence (at least as long as its opening one)
        elif not fence and opening:
            fence = opening.group(1)
        elif not fence:
            details += line.count("<details>") - line.count("</details>")
        ending = (f"{fence}\n" if fence else "") + "</details>\n" * max(0, details)
        if size + len(ending) + len(note) > GITHUB_COMMENT_LIMIT:
            break
        kept, closers = index + 1, ending
    return "".join(lines[:kept]) + closers + note


def render(run: Any, context: Context) -> str:
    """The comment as it is posted (receipts.comment.fit_to_github); render_full gives every line of it."""
    return fit_to_github(render_full(run, context), context.run_url)


def render_full(run: Any, context: Context) -> str:
    head = code(context.head_sha[:7])
    base = str(run.choice.get("base", ""))[:7]
    if not needs_attention(run, context):
        return _short(run, context, head)
    lines = [MARKER, f"### Receipts for the new code {head}" + (f" (old code {code(base)})" if base else ""), "",
             f"**In short:** {_in_short(run, context)}", ""]  # fmt: skip
    for warning in _warnings(run, context):
        lines += [warning, ""]
    parts = [("Tests for this change", _tests_part(run, context)), ("Existing tests", _existing_part(run, context)),
             ("Failures", _failures_part(run, context))]  # fmt: skip
    if _caused(run):  # page 02, step 7: the comment leads with a failure the change caused
        parts.insert(0, parts.pop(2))
    if run.think is not None:
        parts.append(("Release note", _note_part(run)))
    for number, (title, body) in enumerate(parts, start=1):
        lines += [f"#### {number}. {title}", "", *body, ""]
    lines += ["---", _footer(run, context)]
    return "\n".join(lines) + "\n"


def _short(run: Any, context: Context, head: str) -> str:
    """Page 02's four-line form, when nothing needs attention."""
    measure = run.measure or {}
    note = _note(run)
    tests = (
        prose(measure.get("grade", ""), 300)
        if measure and not measure.get("switched_off")
        else "not measured"
    )
    existing = (f"ran {run.chosen.total:,} of {_int((run.full.total if run.full else run.choice.get('total_tests_in_map')) or run.chosen.total):,};"
                f" all passed" if run.chosen.failed == 0 else
                f"ran {run.chosen.total:,}; {run.chosen.failed} failed, none caused by this change")  # fmt: skip
    failures = "none" if not run.investigation else "; ".join(
        f"{n} {VERDICT_WORDS.get(v, v).lower()}" for v, n in _verdicts(run).items()) + f". {NOTHING_TO_DO}"  # fmt: skip
    if note.get("status") == "checked existing":
        release = "your note matches the change (type and content checked)"
    elif note.get("status") == "not needed":
        release = "no note needed"
    elif run.think is None:
        release = "not checked (the AI steps did not run)"
    elif note.get("status") in ("nothing supported", "refused"):
        # The same words as the full form (_note_part); "nothing supported" alone is Receipts' own status word
        # (live, 30 Nov 2026: "Release note: nothing supported.").
        reason = note.get("reason") or "the facts did not support any drafted sentence"
        release = f"no note suggested: {prose(reason, 200)}"
    elif note.get("status") == "switched off":
        release = "not written: switched off in the settings"
    else:
        release = prose(note.get("reason") or "not written", 200)
    lines = [MARKER, f"### Receipts for the new code {head}: nothing needs your attention", "",
             f"- **Tests:** {tests}. No new tests proposed.",
             f"- **Existing tests:** {_link(existing, 'run', context.links)}.",
             f"- **Failures:** {failures}",
             f"- **Release note:** {release}.", "", "---", _footer(run, context)]  # fmt: skip
    return "\n".join(lines) + "\n"

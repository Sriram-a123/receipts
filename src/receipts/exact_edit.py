"""Step 5.3, "Find the exact edit": which edit of the pull request makes the failed test fail (no AI).

WHAT this file does
    - `edits_between(old, new)`: the separate edits (changed blocks of lines)
      between two versions of a file.
    - `with_edits(old, new, chosen)`: the file with only the chosen edits made,
      the others switched off (the old lines put back).
    - `smallest_failing(edits, outcome)`: halves the set of edits again and
      again (delta debugging, a method published in 1999) until the smallest
      set that still makes the test fail is left. A set that cannot even be
      loaded is "unresolved" and is split further.
    - `find_exact_edit(...)`: first a check that the test passes with every
      edit switched off (otherwise the cause is not in these edits, and no edit
      is named); then the commit, when the pull request has several (found by
      halving the list of commits, the method of git bisect); then the edit
      inside it, within a limit of 24 runs in all; past the limit the answer is
      "the whole pull request".

WHY it exists
    "Caused by this change" is of little help on a pull request with thirty
    edits. For the price of a few small runs, the developer is pointed at one
    edit, and step 5.4's explanation must name a line inside it.

WHY this particular way
    - Edits are found as git finds them, on whole lines (`git diff`, with git's
      default way of lining up the two files), so an edit and its line numbers
      are exactly what a reviewer sees as one changed block on the pull
      request's page. Python's difflib can place an added block one line
      higher: on 30 Nov 2026 the comment named lines 268-273 of an addition
      that the pull request's page shows at 269-274. Without git, difflib.
    - The commit is found by halving, not by trying each commit in turn: a pull
      request of 30 commits then costs 5 runs, not up to 29, which leaves the
      24-run limit to the edits. A commit whose code cannot be loaded stops the
      halving, and the edits of the whole pull request are searched instead, so
      no commit is ever named on a guess.
    - Every run goes through the `Outcome` function given by the caller, which
      receives the full text of each file to try (in Receipts: write the files,
      run the one failed test in the sealed box, put the files back), so this
      file is tested without a box.

EXAMPLE
    found = find_exact_edit({"aiohttp/web_response.py": (old, new)}, [], outcome)  # outcome(texts) runs the test
    found["edits"][0]["new_lines"] -> [269, 269]
"""

from __future__ import annotations

import difflib
import functools
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_RUNS = 24  # page 02, 5.3
FAIL, PASS, UNRESOLVED = "fail", "pass", "unresolved"


@dataclass(frozen=True)
class Edit:
    path: str
    old_start: int  # first old line (1-based); for a pure addition, the line it follows
    old_end: int
    new_start: int
    new_end: int
    before: str
    after: str


class RunLimit(Exception):
    """More runs were needed than allowed."""


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


def _git_hunks(old: str, new: str) -> list[tuple[int, int, int, int]] | None:
    """git's hunks between two texts, as (old start, old count, new start, new count); None when git cannot say."""
    with tempfile.TemporaryDirectory() as folder:
        a, b = Path(folder, "a"), Path(folder, "b")
        a.write_text(old, encoding="utf-8", newline="")
        b.write_text(new, encoding="utf-8", newline="")
        # The user's own git settings are left out, so the result is git's default on every computer.
        env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        try:
            done = subprocess.run(["git", "diff", "--no-index", "--no-color", "--no-ext-diff", "--unified=0",
                                   "--diff-algorithm=myers", "--indent-heuristic", "a", "b"],
                                  cwd=folder, capture_output=True, text=True, errors="replace", env=env,
                                  check=False, timeout=60)  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            return None
    if done.returncode not in (0, 1):
        return None
    hunks = [(int(a), int(b or 1), int(c), int(d or 1)) for a, b, c, d in _HUNK.findall(done.stdout)]
    if not hunks and old != new:  # for example a file git takes for binary
        return None
    return hunks


@functools.lru_cache(maxsize=64)
def _opcodes(old: str, new: str) -> tuple[tuple[str, int, int, int, int], ...]:
    """The blocks of the change, as difflib's (tag, i1, i2, j1, j2), lined up as git lines them up."""
    old_lines, new_lines = old.splitlines(keepends=True), new.splitlines(keepends=True)
    hunks = _git_hunks(old, new)
    ops: list[tuple[str, int, int, int, int]] = []
    i = j = 0
    for a, b, c, d in hunks or []:
        i1 = a - 1 if b else a  # a pure addition comes after old line a
        j1 = c - 1 if d else c  # a pure removal comes after new line c
        if i1 - i != j1 - j or i1 < i:  # git counted lines differently (for example a lone carriage return)
            hunks = None
            break
        if i1 > i:
            ops.append(("equal", i, i1, j, j1))
        ops.append(("replace" if b and d else "delete" if b else "insert", i1, i1 + b, j1, j1 + d))
        i, j = i1 + b, j1 + d
    if hunks is None or len(old_lines) - i != len(new_lines) - j:
        matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
        return tuple(matcher.get_opcodes())
    if i < len(old_lines) or j < len(new_lines):
        ops.append(("equal", i, len(old_lines), j, len(new_lines)))
    return tuple(ops)


def edits_between(path: str, old: str, new: str) -> list[Edit]:
    old_lines, new_lines = old.splitlines(keepends=True), new.splitlines(keepends=True)
    return [
        Edit(path, i1 + 1, i2, j1 + 1, j2, "".join(old_lines[i1:i2]), "".join(new_lines[j1:j2]))
        for tag, i1, i2, j1, j2 in _opcodes(old, new)
        if tag != "equal"
    ]


def with_edits(old: str, new: str, chosen: set[tuple[int, int]]) -> str:
    """The file with only the edits whose (old_start, new_start) is in `chosen` made."""
    old_lines, new_lines = old.splitlines(keepends=True), new.splitlines(keepends=True)
    out: list[str] = []
    for tag, i1, i2, j1, j2 in _opcodes(old, new):
        if tag == "equal" or (i1 + 1, j1 + 1) not in chosen:
            out.extend(old_lines[i1:i2])
        else:
            out.extend(new_lines[j1:j2])
    return "".join(out)


# Outcome: run the failed test with the files set to these texts; returns FAIL, PASS or UNRESOLVED.
Outcome = Callable[[dict[str, str]], str]


def smallest_failing(edits: list[Edit], outcome: Callable[[list[Edit]], str]) -> tuple[list[Edit], int]:
    """Delta debugging: the smallest set of edits that still fails; returns it and the unresolved count."""
    current, parts, unresolved = list(edits), 2, 0
    while len(current) >= 2:
        size = -(-len(current) // parts)
        chunks = [current[i : i + size] for i in range(0, len(current), size)]
        reduced = False
        for chunk in chunks:
            result = outcome(chunk)
            unresolved += result == UNRESOLVED
            if result == FAIL:
                current, parts, reduced = chunk, 2, True
                break
        if not reduced and len(chunks) > 2:
            for chunk in chunks:
                rest = [e for e in current if e not in chunk]
                result = outcome(rest)
                unresolved += result == UNRESOLVED
                if result == FAIL:
                    current, parts, reduced = rest, max(parts - 1, 2), True
                    break
        if not reduced:
            if parts >= len(current):
                break
            parts = min(len(current), parts * 2)
    return current, unresolved


def find_exact_edit(
    files: dict[str, tuple[str, str]],
    commits: list[dict[str, str]],
    outcome: Outcome,
    *,
    max_runs: int = MAX_RUNS,
) -> dict[str, Any]:
    """The commit, then the smallest set of edits inside it, that makes the failed test fail.

    files: path -> (old text, new text). commits: the pull request's commits, oldest
    first, each {"sha": ..., path: that file's text at that commit}. The commit step
    is used only when there are two or more commits and the last one holds exactly
    the new texts (otherwise the commits do not lead to the code that was tested).
    """
    runs = 0

    def counted(texts: dict[str, str]) -> str:
        nonlocal runs
        if runs >= max_runs:
            raise RunLimit
        runs += 1
        return outcome(texts)

    base = {path: old for path, (old, _new) in files.items()}
    target = {path: new for path, (_old, new) in files.items()}
    commit_sha = None
    try:
        # Delta debugging rests on two facts: with every edit made the test fails (the verdict proved it), and
        # with none made it passes. Check the second first: if the test fails even with all these edits
        # switched off, the cause lies elsewhere in the pull request (its tests, their setup, other files),
        # and naming one of these edits would be wrong.
        if counted(dict(base)) == FAIL:
            return {"status": "outside these edits", "commit": None, "edits": [], "runs": runs,
                    "reason": "the test fails even with every edit of the project's code switched off"}  # fmt: skip
        states = [{path: commit.get(path, base[path]) for path in files} for commit in commits]
        if len(commits) > 1 and states[-1] == target:
            # The first commit whose code fails, by halving: the old code passes (checked above) and the last
            # commit fails (the verdict), so the answer lies between them.
            low, high, settled = 0, len(commits) - 1, True
            while low < high:
                middle = (low + high) // 2
                result = counted(states[middle])
                if result == UNRESOLVED:  # that commit's code cannot be loaded: no commit is named on a guess
                    settled = False
                    break
                if result == FAIL:
                    high = middle
                else:
                    low = middle + 1
            if settled:
                commit_sha = commits[high]["sha"]
                base = states[high - 1] if high > 0 else base
                target = states[high]
        edits = [e for path in files for e in edits_between(path, base[path], target[path])]
        if len(edits) <= 1:
            return {
                "status": "found",
                "commit": commit_sha,
                "edits": [_as_dict(e) for e in edits],
                "runs": runs,
            }

        def with_only(chosen: list[Edit]) -> str:
            keys = {(e.path, e.old_start, e.new_start) for e in chosen}
            texts = {
                path: with_edits(base[path], target[path], {(o, n) for p, o, n in keys if p == path})
                for path in files
            }
            return counted(texts)

        smallest, unresolved = smallest_failing(edits, with_only)
    except RunLimit:
        return {"status": "the whole pull request", "commit": commit_sha, "edits": [], "runs": runs,
                "reason": f"more than {max_runs} runs were needed"}  # fmt: skip
    return {"status": "found", "commit": commit_sha, "edits": [_as_dict(e) for e in smallest], "runs": runs,
            "unresolved": unresolved}  # fmt: skip


def _as_dict(edit: Edit) -> dict[str, Any]:
    return {
        "path": edit.path,
        "old_lines": [edit.old_start, edit.old_end],
        "new_lines": [edit.new_start, edit.new_end],
        "before": edit.before[:1500],
        "after": edit.after[:1500],
    }

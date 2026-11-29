"""Who and what starts Receipts on a pull request (page 02, "What a team can switch off or change").

WHAT this file does
    `should_start(start, pull_request, changed_paths)` reads the project's
    [start] settings and the pull request's own record from GitHub (its labels,
    whether it is a draft, its author's relation to the repository) and says
    whether Receipts runs on it, with the reason:
        label      if set: only pull requests that carry this label
        drafts     whether unfinished (draft) pull requests are checked
        outsiders  whether pull requests from people who cannot write to the
                   repository are checked (the AI job never runs for them in
                   the first version, whatever this says)
        paths      if set: only when a changed file is under one of these
                   (read like .gitignore, as everywhere in the settings)

WHY it exists
    A team decides where Receipts' runs are worth their minutes. The decision is
    taken once, at the start, and every later step and the comment follow it.

WHY this particular way
    - The author's relation to the repository is GitHub's own record
      (author_association), never something the pull request writes.
    - When Receipts does not start, it says why in the run's log and posts
      nothing: a silent skip would look like a broken tool.

EXAMPLE
    should_start(Start(label="receipts"), {"labels": [], "draft": False}, ["aiohttp/web.py"])
    -> (False, 'the pull request does not carry the label "receipts"')
"""

from __future__ import annotations

from typing import Any

from receipts.changes import matches
from receipts.settings import Start

WRITERS = frozenset(
    {"OWNER", "MEMBER", "COLLABORATOR"}
)  # GitHub's names for people who can write to a repository


def can_write(pull_request: dict[str, Any]) -> bool:
    return str(pull_request.get("author_association", "")).upper() in WRITERS


def should_start(start: Start, pull_request: dict[str, Any], changed_paths: list[str]) -> tuple[bool, str]:
    labels = {
        str(label.get("name", "")) for label in pull_request.get("labels", []) if isinstance(label, dict)
    }
    if start.label and start.label not in labels:
        return False, f'the pull request does not carry the label "{start.label}"'
    if not start.drafts and pull_request.get("draft"):
        return False, "draft pull requests are not checked (settings [start] drafts = false)"
    if not start.outsiders and not can_write(pull_request):
        return (
            False,
            "pull requests from people who cannot write here are not checked ([start] outsiders = false)",
        )
    if start.paths and not any(matches(path, pattern) for path in changed_paths for pattern in start.paths):
        return False, "no changed file is under the folders in settings [start] paths"
    return True, "starts"

"""Step 8, the release note: the rules, the type by rule, and the fixed checks (no AI).

WHAT this file does
    - `NotesRules`: the project's own rules for release notes, read from the
      [notes] section of .github/receipts.toml (page 02, step 8.1: learned once
      when Receipts is set up, and written there for a person to correct).
    - `type_by_rule(kinds, interface_diff, rules)`: decides by rule whether a note
      is needed and narrows its type (step 8.3): a removed public name forces
      "breaking", a new one forces "feature"; documentation, tests or CI files
      only need no note; otherwise the AI may choose among the remaining types,
      giving its reason.
    - `existing_notes(paths, rules)`: the notes the pull request already adds
      (step 8.6 checks those instead of drafting one).
    - `fixed_checks(text, note_type, rules, known_names)`: the checks that need
      no AI (step 8.5): the type exists in the project's rules, no issue or pull
      request number is written in the text (the project's tool adds those), and
      every code name written ``like_this`` exists in the change or the public
      interface.
    - `towncrier_accepts(...)`: the project's own tool must accept the note; it
      is run in draft mode on a temporary copy, so no file of the project changes.

WHY it exists
    The note tells users what changed, in the project's own format. The rules and
    the checks keep the AI's draft inside what the project already asks of every
    contributor, and inside what the facts support.

WHY this particular way
    - The rules come from the project's own files (aiohttp: [tool.towncrier] in
      pyproject.toml and CHANGES/README.rst), copied into Receipts' settings so a
      person can read and correct them in one place.
    - Rules decide what can be decided without judgment (a removed name IS a
      breaking change); the AI only chooses inside what the rules leave open.
    - A code name in the note that exists nowhere is the most common way a note
      becomes untrue, and it can be checked without any AI.

EXAMPLE
    type_by_rule({"code"}, {"added": [], "removed": ["aiohttp.web.X"], "reshaped": []}, rules)
    -> {"needed": True, "forced_type": "breaking", ...}
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

NO_NOTE_KINDS = {"no_tests_read", "test", "test_data", "shared_setup"}  # receipts.changes kinds no user sees
_NUMBER_IN_TEXT = re.compile(r"(#\d+|\b(issue|pull request|PR)\s*#?\d+)", re.IGNORECASE)
_CODE_NAME = re.compile(r"``([^`]+)``|:(?:py:)?\w+:`~?([^`]+)`")


@dataclass(frozen=True)
class NotesRules:
    folder: str = "CHANGES/"
    filename: str = "{issue}.{type}.rst"
    types: list[str] = field(default_factory=list)
    contributor_types: list[str] = field(default_factory=list)  # types meant for contributors, not users
    tense: str = "past"
    audience: str = "users"
    numbers_in_text: bool = False  # the project's tool adds issue numbers itself


def type_by_rule(kinds: set[str], interface_diff: dict[str, list[str]], rules: NotesRules) -> dict[str, Any]:
    """Whether a note is needed, and which types are left for the AI to choose from."""
    if kinds and kinds <= NO_NOTE_KINDS:
        return {
            "needed": False,
            "forced_type": None,
            "allowed": [t for t in rules.types if t in rules.contributor_types],
            "reason": "only tests, or files on the project's no_tests_read list, changed",
        }
    if interface_diff.get("removed"):
        return {"needed": True, "forced_type": "breaking", "allowed": ["breaking"],
                "reason": f"a public name was removed: {interface_diff['removed'][0]}"}  # fmt: skip
    if interface_diff.get("added"):
        return {"needed": True, "forced_type": "feature", "allowed": ["feature"],
                "reason": f"a public name was added: {interface_diff['added'][0]}"}  # fmt: skip
    user_types = [
        t for t in rules.types if t not in rules.contributor_types and t not in ("breaking", "feature")
    ]
    return {"needed": True, "forced_type": None, "allowed": user_types,
            "reason": "no public name was added or removed: the type is chosen among the rest, with a reason"}  # fmt: skip


def existing_notes(added_paths: list[str], rules: NotesRules) -> list[dict[str, str]]:
    """The notes a pull request adds: their file, issue number and type (by the project's file-name rule)."""
    notes = []
    for path in added_paths:
        if not path.startswith(rules.folder):
            continue
        parts = PurePosixPath(path).name.split(".")
        if len(parts) >= 3:
            notes.append({"path": path, "issue": parts[0], "type": parts[1]})
    return notes


def code_names(text: str) -> list[str]:
    """Code names written in the note: ``name`` or a reStructuredText role such as :py:meth:`~a.b.c`."""
    names = []
    for match in _CODE_NAME.finditer(text):
        name = (match.group(1) or match.group(2) or "").strip()
        if name:
            names.append(name)
    return names


def fixed_checks(text: str, note_type: str, rules: NotesRules, known_names: set[str]) -> list[str]:
    """Problems found without any AI; an empty list means the note passes."""
    problems = []
    if note_type not in rules.types:
        problems.append(f"the type {note_type!r} is not one of the project's types")
    if not rules.numbers_in_text and _NUMBER_IN_TEXT.search(text):
        problems.append("the text names an issue or pull request number; the project's tool adds those")
    for name in code_names(text):
        last = name.split(".")[-1].rstrip("()")
        if name not in known_names and last not in known_names:
            problems.append(
                f"the code name {name!r} exists neither in the change nor in the public interface"
            )
    return problems


def towncrier_accepts(project_root: Path, rules: NotesRules, issue: str, note_type: str, text: str) -> bool:
    """Run the project's own note tool in draft mode on a temporary copy; True if it accepts the note."""
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp)
        shutil.copytree(project_root / rules.folder, copy / rules.folder)
        for name in ("pyproject.toml", "towncrier.toml"):
            if (project_root / name).exists():
                shutil.copyfile(project_root / name, copy / name)
        fragment = copy / rules.folder / rules.filename.format(issue=issue, type=note_type)
        fragment.write_text(text.rstrip() + "\n")
        done = subprocess.run(
            ["towncrier", "build", "--draft", "--version", "0.0.0", "--name", "project", "--dir", str(copy)],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        first_words = " ".join(text.split()[:4])
        return done.returncode == 0 and first_words in " ".join(done.stdout.split())

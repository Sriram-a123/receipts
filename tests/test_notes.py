"""Tests for step 8's rules, type by rule and fixed checks (no AI).

WHAT is tested, and WHY
    - The type by rule (page 02, step 8.3): a removed public name forces
      "breaking", a new one "feature", tests and files no test reads only need no note,
      and otherwise the AI may choose only among the user-facing types left.
    - The fixed checks (step 8.5): an unknown type, an issue number in the text,
      and a code name that exists nowhere are each caught.
    - On aiohttp's REAL notes (129, recorded and redacted): only the three names
      that no longer exist in today's code are flagged. Values, files, other
      roles (:user:, :file:), Python's own names and other packages' names are
      not code names of the project. The earlier rule flagged most of them.
    - A rule's type is forced only when the project has that type.
    - Existing notes are read by the project's file-name rule.
    - aiohttp's real note tool accepts a well-formed note (when the copy of
      aiohttp is present on this machine; skipped elsewhere).
The rules are aiohttp's: its towncrier types and its CHANGES/README.rst.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from receipts.notes import (
    NotesRules,
    code_names,
    existing_notes,
    fixed_checks,
    projects_name_problem,
    towncrier_accepts,
    type_by_rule,
)

AIOHTTP = NotesRules(
    types=["bugfix", "feature", "deprecation", "breaking", "doc", "packaging", "contrib", "misc"],
    contributor_types=["doc", "contrib", "misc"],
)
COPY = Path.home() / "code" / "aiohttp-receipts-demo"


def test_type_by_rule():
    none = {"added": [], "removed": [], "reshaped": []}
    assert (
        type_by_rule({"code"}, {**none, "removed": ["aiohttp.web.X"]}, AIOHTTP)["forced_type"] == "breaking"
    )
    assert type_by_rule({"code"}, {**none, "added": ["aiohttp.web.Y"]}, AIOHTTP)["forced_type"] == "feature"
    docs = type_by_rule({"no_tests_read", "test"}, none, AIOHTTP)
    assert docs["needed"] is False and set(docs["allowed"]) == {"doc", "contrib", "misc"}
    open_choice = type_by_rule({"code"}, none, AIOHTTP)
    assert open_choice["forced_type"] is None and open_choice["allowed"] == [
        "bugfix",
        "deprecation",
        "packaging",
    ]


def test_fixed_checks():
    known = {"aiohttp", "StreamResponse.last_modified", "last_modified", "StreamResponse", "URL"}
    good = ("Deprecated passing a naive datetime to ``StreamResponse.last_modified``; ``None`` resets it, as"
            ' with ``"gzip"`` -- by :user:`someone`. See :file:`AGENTS.md` and ``datetime.datetime``.')  # fmt: skip
    assert fixed_checks(good, "deprecation", AIOHTTP, known) == []
    problems = fixed_checks("Fixed #5304 in ``StreamResponse.made_up_name``.", "bugfixes", AIOHTTP, known)
    assert len(problems) == 3  # the type, the number, and a name of the project that exists nowhere


NOTES = Path(__file__).parent / "fixtures" / "aiohttp_notes"


def test_on_aiohttps_real_notes_only_names_gone_from_the_code_are_flagged():
    known = set(json.loads((NOTES / "project-names.json").read_text()))
    flagged, checked = {}, 0
    for note in sorted((NOTES / "CHANGES").glob("*.rst")):
        for name in code_names(note.read_text()):
            checked += 1
            if projects_name_problem(name, known):
                flagged.setdefault(name, note.name)
    assert checked == 189
    # Each one is gone from today's code: removed by that very pull request (whose old code still holds it, so
    # in its own run it is found), or long ago.
    assert flagged == {"aiohttp.pytest_plugin": "10762.breaking.rst", "BaseRequest.has_body": "3931.breaking.rst",
                       "Application.make_handler": "3939.breaking.rst"}  # fmt: skip


def test_a_rules_type_is_forced_only_when_the_project_has_it():
    towncrier_default = NotesRules(types=["feature", "bugfix", "doc", "removal", "misc"],
                                   contributor_types=["doc", "misc"])  # fmt: skip
    removed = type_by_rule(
        {"code"}, {"added": [], "removed": ["pkg.gone"], "reshaped": []}, towncrier_default
    )
    assert (
        removed["forced_type"] is None and "removal" in removed["allowed"]
    )  # the AI chooses, told what changed
    assert "a public name was removed: pkg.gone" in removed["reason"]
    added = type_by_rule({"code"}, {"added": ["pkg.new"], "removed": [], "reshaped": []}, towncrier_default)
    assert added["forced_type"] == "feature"


def test_code_names_and_existing_notes():
    assert code_names("Use :py:meth:`~aiohttp.web.StreamResponse.last_modified` or ``x.y``.") == [
        "aiohttp.web.StreamResponse.last_modified",
        "x.y",
    ]
    notes = existing_notes(
        ["CHANGES/5304.deprecation.rst", "aiohttp/web.py", "CHANGES/.TEMPLATE.rst"], AIOHTTP
    )
    assert notes == [{"path": "CHANGES/5304.deprecation.rst", "issue": "5304", "type": "deprecation"}]


@pytest.mark.skipif(not (COPY / "CHANGES").exists(), reason="the copy of aiohttp is not here")
def test_aiohttp_note_tool_accepts_a_well_formed_note():
    text = "Deprecated passing a naive datetime to ``StreamResponse.last_modified`` -- by :user:`someone`."
    assert towncrier_accepts(COPY, AIOHTTP, "99999", "deprecation", text)

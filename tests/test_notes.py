"""Tests for step 8's rules, type by rule and fixed checks (no AI).

WHAT is tested, and WHY
    - The type by rule (page 02, step 8.3): a removed public name forces
      "breaking", a new one "feature", tests and files no test reads only need no note,
      and otherwise the AI may choose only among the user-facing types left.
    - The fixed checks (step 8.5): an unknown type, an issue number in the text,
      and a code name that exists nowhere are each caught.
    - Existing notes are read by the project's file-name rule.
    - aiohttp's real note tool accepts a well-formed note (when the copy of
      aiohttp is present on this machine; skipped elsewhere).
The rules are aiohttp's: its towncrier types and its CHANGES/README.rst.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from receipts.notes import (
    NotesRules,
    code_names,
    existing_notes,
    fixed_checks,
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
    known = {"StreamResponse.last_modified", "last_modified", "StreamResponse"}
    good = "Deprecated passing a naive datetime to ``StreamResponse.last_modified``."
    assert fixed_checks(good, "deprecation", AIOHTTP, known) == []
    problems = fixed_checks("Fixed #5304 in ``made_up_name``.", "bugfixes", AIOHTTP, known)
    assert len(problems) == 3


def test_code_names_and_existing_notes():
    assert code_names("Use :py:meth:`~aiohttp.web.StreamResponse.last_modified` or ``x.y``.") == [
        "aiohttp.web.StreamResponse.last_modified",
        "x.y",
    ]
    notes = existing_notes(["CHANGES/5304.deprecation.rst", "aiohttp/web.py"], AIOHTTP)
    assert notes == [{"path": "CHANGES/5304.deprecation.rst", "issue": "5304", "type": "deprecation"}]


@pytest.mark.skipif(not (COPY / "CHANGES").exists(), reason="the copy of aiohttp is not here")
def test_aiohttp_note_tool_accepts_a_well_formed_note():
    text = "Deprecated passing a naive datetime to ``StreamResponse.last_modified`` -- by :user:`someone`."
    assert towncrier_accepts(COPY, AIOHTTP, "99999", "deprecation", text)

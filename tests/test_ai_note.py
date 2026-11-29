"""Tests for step 8's AI part, with stand-in model answers (no real Claude call).

WHAT is tested, and WHY
    - Page 02's own example: a pull request that adds a deprecation warning to
      StreamResponse.last_modified. The writer drafts two sentences; the checker
      supports one and not the other; only the supported one is kept.
    - A draft whose type breaks the rules (a removed public name forces
      "breaking") is refused, not shown.
    - A sentence citing a source that does not exist is cut without asking.
    - The checking call sees only the sentence and the sources it cites.
    - A documentation-only change needs no note and asks the model nothing.
    - An existing note with the wrong type is caught (step 8.6).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from receipts.ai.model import StandInModel
from receipts.ai.note import check_existing_note, gather_facts, write_note
from receipts.notes import NotesRules

RULES = NotesRules(
    types=["bugfix", "feature", "deprecation", "breaking", "doc", "packaging", "contrib", "misc"],
    contributor_types=["doc", "contrib", "misc"],
)
NO_CHANGE = {"added": [], "removed": [], "reshaped": []}
KNOWN = {"StreamResponse.last_modified", "last_modified", "StreamResponse"}
COPY = Path.home() / "code" / "aiohttp-receipts-demo"


def _facts(interface=NO_CHANGE):
    return gather_facts(
        title="Deprecate offset-naive datetimes in StreamResponse.last_modified",
        body="Setting last_modified to a naive datetime now shows a DeprecationWarning; the value is still UTC.",
        issue="Naive datetimes are silently treated as UTC.",
        interface_diff=interface,
        table_rows=[
            {"before": "silent", "after": "DeprecationWarning", "test": "test_last_modified_naive_warns"}
        ],
    )


def test_the_supported_sentence_is_kept_and_the_other_cut():
    writer = StandInModel([{
        "type": "deprecation",
        "type_reason": "the change adds a warning and removes nothing",
        "sentences": [
            {"text": "Deprecated passing a naive datetime to ``StreamResponse.last_modified``.",
             "sources": ["pull_request.text", "table.row1"]},
            {"text": "Made responses twice as fast.", "sources": ["pull_request.text"]},
        ],
    }])  # fmt: skip
    checker = StandInModel(
        [{"supported": True, "reason": "stated"}, {"supported": False, "reason": "not stated"}]
    )
    result = write_note(writer, checker, _facts(), RULES, kinds={"code"}, known_names=KNOWN,
                        project_root=COPY if (COPY / "CHANGES").exists() else None, issue_number="5304")  # fmt: skip
    assert result["status"] == "drafted", result
    assert result["text"] == "Deprecated passing a naive datetime to ``StreamResponse.last_modified``."
    assert result["file"] == "5304.deprecation.rst"
    assert result["cut"][0]["text"] == "Made responses twice as fast."
    # The checker saw one sentence and only its own sources.
    first = checker.questions[0]["material"]
    assert set(first["sources"]) == {"pull_request.text", "table.row1"}


def test_a_type_outside_the_rules_is_refused():
    removed = {**NO_CHANGE, "removed": ["aiohttp.web.OldName"]}
    writer = StandInModel([{"type": "bugfix", "type_reason": "x", "sentences": []}])
    result = write_note(writer, StandInModel([]), _facts(removed), RULES, kinds={"code"}, known_names=KNOWN,
                        project_root=None, issue_number="1")  # fmt: skip
    assert result["status"] == "refused"
    assert "breaking" in writer.questions[0]["instructions"]


def test_a_made_up_source_is_cut_without_asking():
    writer = StandInModel([{"type": "bugfix", "type_reason": "x",
                            "sentences": [{"text": "Fixed it.", "sources": ["memory"]}]}])  # fmt: skip
    checker = StandInModel([])
    result = write_note(writer, checker, _facts(), RULES, kinds={"code"}, known_names=KNOWN,
                        project_root=None, issue_number="1")  # fmt: skip
    assert result["status"] == "nothing supported" and checker.questions == []


def test_documentation_only_needs_no_note_and_asks_nothing():
    writer = StandInModel([])
    result = write_note(writer, StandInModel([]), _facts(), RULES, kinds={"no_tests_read"}, known_names=KNOWN,
                        project_root=None, issue_number="1")  # fmt: skip
    assert result["status"] == "not needed" and writer.questions == []


@pytest.mark.parametrize("supported", [True, False])
def test_existing_note_checks(supported):
    removed = {**NO_CHANGE, "removed": ["aiohttp.web.OldName"]}
    checker = StandInModel([{"supported": supported, "reason": "r"}])
    note = {"path": "CHANGES/7.bugfix.rst", "issue": "7", "type": "bugfix"}
    result = check_existing_note(checker, note, "Removed ``StreamResponse``.", _facts(removed), RULES,
                                 kinds={"code"}, known_names=KNOWN)  # fmt: skip
    assert result["status"] == "problems"
    assert any("should be 'breaking'" in p for p in result["problems"])

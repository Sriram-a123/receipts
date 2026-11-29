"""Tests for step 10.3, the record of misses and the widening it causes.

WHAT is tested, and WHY
    - After a merge, only a test that fails now, was not chosen, and never
      failed on the main code before counts as a miss; a flaky or already
      broken test is not step 3's mistake.
    - The record keeps the last 50 merges.
    - The choice widens one level per recent merge with a miss, at most two,
      and stops widening only after a person records their review in the
      settings file.
"""

from __future__ import annotations

from receipts.ledger import LEDGER_LENGTH, add_entry, after_merge_misses, widen_level

CHOICE = {"targets": {"tests/test_web_response.py": ["changed test file"]}}


def test_after_merge_misses():
    results = {
        "tests/test_web_response.py::test_a": "failed",  # chosen through its file: not a miss
        "tests/test_client.py::test_new_break": "failed",  # not chosen, never failed before: a miss
        "tests/test_run_app.py::test_flaky": "failed",  # failed on main before: not a miss
        "tests/test_client.py::test_fine": "passed",
    }
    history = [{"not_passed": {"tests/test_run_app.py::test_flaky": "failed"}}]
    assert after_merge_misses(results, CHOICE, history) == ["tests/test_client.py::test_new_break"]


def test_the_record_keeps_the_last_50_merges():
    ledger: list[dict] = []
    for n in range(LEDGER_LENGTH + 3):
        ledger = add_entry(ledger, {"commit": f"c{n}"})
    assert len(ledger) == LEDGER_LENGTH and ledger[0]["commit"] == "c3"


def test_widening_and_review():
    ledger = [
        {"commit": "aaa111", "trial_misses": [], "after_merge_misses": []},
        {"commit": "bbb222", "trial_misses": ["t1"], "after_merge_misses": []},
        {"commit": "ccc333", "trial_misses": [], "after_merge_misses": ["t2"]},
        {"commit": "ddd444", "trial_misses": [], "after_merge_misses": ["t3"]},
    ]
    assert widen_level(ledger, None) == 2  # at most two levels
    assert widen_level(ledger, "ccc333") == 1  # a person looked through ccc333; one miss after it
    assert widen_level(ledger, "ddd444") == 0
    assert widen_level([], None) == 0


def test_objections_count_only_writers_and_keep_only_the_part():
    from receipts.ledger import objections

    comments = [
        {"author_association": "MEMBER", "body": "/receipts wrong failures\nthe test is flaky, not ours"},
        {"author_association": "NONE", "body": "/receipts wrong note"},  # a stranger: not counted
        {"author_association": "OWNER", "body": "Thanks!\n/receipts wrong question it was intended"},
        {"author_association": "COLLABORATOR", "body": "/receipts wrong colour"},  # not a part of the comment
    ]
    assert objections(comments) == [{"part": "failures"}, {"part": "question"}]


def test_what_the_merged_code_took_from_the_suggestions():
    from receipts.ledger import applied

    think = {"cost_usd": 0.92, "note": {"status": "drafted", "path": "CHANGES/5304.deprecation.rst"},
             "writing": {"status": "ran", "questions": ["q"], "kept": [
                 {"test": "test_naive_warns", "file": "tests/test_web_response.py"},
                 {"test": "test_aware_quiet", "file": "tests/test_web_response.py"}]}}  # fmt: skip
    files = {"tests/test_web_response.py": "def test_naive_warns():\n    pass\n",
             "CHANGES/5304.deprecation.rst": "Deprecated ..."}  # fmt: skip
    facts = applied(think, lambda path: path in files, files.get)
    assert facts == {"tests_suggested": 2, "tests_applied": 1, "questions": 1, "note_suggested": True,
                     "note_applied": True, "ai_cost_usd": 0.92}  # fmt: skip

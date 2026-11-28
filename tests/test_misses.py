"""Tests for step 10.2, counting misses in the trial period.

WHAT is tested, and WHY
    A miss must satisfy all four conditions of page 02: failed in the full run,
    not chosen by step 3, fails again on the new code, passes on the old code.
    A flaky test (passes on its rerun) and an already-broken test (fails on the
    old code too) must NOT count: neither is a mistake of step 3. A test chosen
    through its file or folder is chosen. The box is replaced by stand-ins.
"""

from __future__ import annotations

from receipts.misses import find_misses, was_chosen

CHOICE = {
    "targets": {"tests/test_web_response.py::test_last_modified_string": [], "tests/test_helpers.py": []}
}


def test_a_real_miss():
    [result] = find_misses(
        ["tests/test_client.py::test_x"],
        CHOICE,
        run_new=lambda t: (False, "boom"),
        run_old=lambda t: (True, ""),
    )
    assert result == {
        "test": "tests/test_client.py::test_x",
        "fails_again_on_new": True,
        "passes_on_old": True,
        "miss": True,
    }


def test_flaky_and_already_broken_tests_are_not_misses():
    flaky = find_misses(
        ["tests/test_a.py::t"], CHOICE, run_new=lambda t: (True, ""), run_old=lambda t: (True, "")
    )
    broken = find_misses(
        ["tests/test_a.py::t"], CHOICE, run_new=lambda t: (False, "x"), run_old=lambda t: (False, "x")
    )
    assert flaky[0]["miss"] is False and broken[0]["miss"] is False


def test_chosen_tests_are_never_checked():
    calls = []
    results = find_misses(
        ["tests/test_helpers.py::test_anything", "tests/test_web_response.py::test_last_modified_string"],
        CHOICE,
        run_new=lambda t: calls.append(t) or (False, ""),
        run_old=lambda t: (True, ""),
    )
    assert results == [] and calls == []


def test_was_chosen_through_file_and_folder():
    choice = {"targets": {"tests/sub": [], "tests/test_b.py": []}}
    assert was_chosen("tests/sub/test_c.py::t", choice)
    assert was_chosen("tests/test_b.py::t[1]", choice)
    assert not was_chosen("tests/test_bb.py::t", choice)

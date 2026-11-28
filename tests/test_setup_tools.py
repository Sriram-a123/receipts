"""Tests for the setup tools: reading GitHub pages, the proof's pool and split, and CI-run triage.

WHAT is tested, and WHY
    - receipts.gh.join_pages: `gh api --paginate` can print several JSON
      documents one after another. If they were joined wrongly, the proof would
      silently miss pull requests or CI runs. Tested on two RECORDED real
      answers from GitHub (tests/fixtures), one whose pages are lists and one
      whose pages are objects holding the list under "workflow_runs".
    - receipts.pool: a recorded real aiohttp pull request (14490, which changes
      aiohttp/http_parser.py and its test) must be recognised as a source-code
      change opened after the training cutoff; the split must be the same every
      time for the same seed, and the groups must never overlap.
    - receipts.ci_copy: "failed, then passed on a re-run" must count as
      intermittent, and cancelled jobs (GitHub cancels the rest of the matrix
      after the first failure) must not count as failed.

The fixtures were recorded on 28 Nov 2026 with `gh api` and minimally redacted
(account details of people replaced by "redacted"); see the fixture files.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from receipts.ci_copy import classify_attempts, failed_jobs, needs_copy
from receipts.gh import _split_json_documents, join_pages
from receipts.pool import is_source_change, pool_entry, split_pool

FIXTURES = Path(__file__).parent / "fixtures"


# ---- receipts.gh -----------------------------------------------------------------------------


def test_join_pages_objects_holding_the_list():
    # Three real pages of one run each, written back to back by `gh api --paginate`.
    text = (FIXTURES / "stale_runs_paginated_raw.txt").read_text()
    pages = _split_json_documents(text)
    assert len(pages) == 3
    runs = join_pages(text, items_key="workflow_runs")
    assert len(runs) == pages[0]["total_count"] == 3
    assert len({run["id"] for run in runs}) == 3  # no page counted twice


def test_join_pages_list_pages():
    text = (FIXTURES / "pr_14490_files_paginated_raw.txt").read_text()
    files = join_pages(text)
    assert [f["filename"] for f in files] == [
        "THREAT_MODEL.md",
        "aiohttp/http_parser.py",
        "tests/test_http_parser.py",
    ]


# ---- receipts.pool ---------------------------------------------------------------------------


def test_pool_entry_on_a_recorded_pull_request():
    pr = json.loads((FIXTURES / "pr_14490.json").read_text())
    files = join_pages((FIXTURES / "pr_14490_files_paginated_raw.txt").read_text())
    entry = pool_entry(pr, files)
    assert entry["number"] == 14490
    assert entry["source_change"] is True
    assert entry["changes_tests"] is True
    assert entry["has_change_note"] is False
    assert entry["opened_before_cutoff"] is False  # opened 26 Nov 2026
    assert entry["author_is_bot"] is False
    # The three commits needed to replay it are all kept.
    assert len(entry["base_sha"]) == len(entry["head_sha"]) == len(entry["merge_commit_sha"]) == 40
    # No account details are stored.
    assert "user" not in entry


@pytest.mark.parametrize(
    ("filenames", "expected"),
    [
        (["aiohttp/web_response.py", "CHANGES/123.bugfix.rst"], True),
        (["docs/client.rst", "tests/test_client.py"], False),
        (["aiohttp/_http_parser.pyx"], False),  # C-extension source: not testable in pure-Python mode
        (["requirements/test.txt"], False),
    ],
)
def test_is_source_change(filenames, expected):
    assert is_source_change(filenames) is expected


def test_split_is_repeatable_and_groups_do_not_overlap():
    numbers = list(range(1000, 1100))
    first = split_pool(numbers, seed=20261128, sizes={"tune": 10, "scored_ai": 20})
    again = split_pool(list(reversed(numbers)), seed=20261128, sizes={"tune": 10, "scored_ai": 20})
    assert first == again  # same seed, same set -> same groups, whatever the input order
    assert len(first["tune"]) == 10 and len(first["scored_ai"]) == 20
    assert len(first["scored_no_ai"]) == 70
    everything = first["tune"] + first["scored_ai"] + first["scored_no_ai"]
    assert sorted(everything) == numbers  # every number used exactly once


def test_split_refuses_a_pool_that_is_too_small():
    with pytest.raises(ValueError):
        split_pool([1, 2, 3], seed=1, sizes={"tune": 10})


# ---- receipts.ci_copy ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("conclusions", "kind"),
    [
        (["failure", "success"], "intermittent"),
        (["failure", "failure"], "failed"),
        (["success"], "passed"),
        (["timed_out", "success"], "intermittent"),
        (["success", "failure"], "failed"),
    ],
)
def test_classify_attempts(conclusions, kind):
    assert classify_attempts(conclusions) == kind


def test_needs_copy_and_failed_jobs():
    assert needs_copy({"conclusion": "failure", "run_attempt": 1})
    assert needs_copy({"conclusion": "success", "run_attempt": 2})  # re-run: an earlier attempt had a problem
    assert not needs_copy({"conclusion": "success", "run_attempt": 1})
    jobs = [
        {"id": 1, "conclusion": "failure"},
        {"id": 2, "conclusion": "cancelled"},  # cancelled by fail-fast, not a failure of its own
        {"id": 3, "conclusion": "timed_out"},
        {"id": 4, "conclusion": "success"},
    ]
    assert [job["id"] for job in failed_jobs(jobs)] == [1, 3]

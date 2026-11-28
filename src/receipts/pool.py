"""Choosing and splitting the old pull requests that the proof replays.

WHAT this file does
    1. `pool_entry` turns one merged aiohttp pull request into a small record:
       its number, title, dates, the three commits needed to replay it (the
       base it started from, its last commit, and the commit it was merged as),
       the files it changed, and whether it counts as a source-code change.
    2. `split_pool` splits the source-code changes into fixed groups with a
       fixed random seed, BEFORE Receipts runs on any of them.

WHY it exists
    The proof answers "does Receipts work on pull requests it has never seen?"
    Two rules keep that answer honest:
    - Only pull requests merged after the AI's training cutoff are used, so the
      AI cannot have seen them. Each record says whether the pull request was
      OPENED before the cutoff, so results can be given with and without those.
    - The groups are fixed before any run. The pull requests used to tune
      Receipts are never scored, and the scored ones are never used for tuning;
      otherwise the score would only show that Receipts was adjusted to fit
      those exact pull requests.

WHY this particular way
    - "Source-code change" means the pull request changed at least one Python
      file inside the aiohttp/ package. Receipts runs aiohttp in pure-Python mode
      (no C extensions), so a change only to .pyx, .c or generated files cannot
      be tested in the box and is left out. Pull requests that change only
      tests, docs, CHANGES fragments or requirements have no source change for
      Receipts to judge.
    - The split shuffles with Python's random.Random(seed). The seed and the
      sorted input are written into the split file, so anyone can redo the
      split and get exactly the same groups.
    - The author's login is not stored; only whether the author is a bot.

EXAMPLE
    entry = pool_entry(pr_json, files_json)   # one record
    groups = split_pool([e["number"] for e in pool if e["source_change"]],
                        seed=20261128, sizes={"tune": 10, "scored_ai": 20})
    # groups["tune"] -> 10 numbers, groups["scored_ai"] -> 20 numbers,
    # groups["scored_no_ai"] -> all the rest
"""

from __future__ import annotations

import random
from typing import Any

# Pull requests opened before this date may have been seen by the AI in training.
TRAINING_CUTOFF = "2026-07-01"


def is_source_change(filenames: list[str]) -> bool:
    """True when at least one changed file is a Python file inside the aiohttp package.

    Example: ["aiohttp/web_response.py", "CHANGES/123.bugfix.rst"] -> True
             ["docs/client.rst", "tests/test_client.py"]          -> False
             ["aiohttp/_http_parser.pyx"]                         -> False (C extension source)
    """
    return any(name.startswith("aiohttp/") and name.endswith(".py") for name in filenames)


def pool_entry(pr: dict[str, Any], files: list[dict[str, Any]]) -> dict[str, Any]:
    """Build the record the proof keeps for one merged pull request."""
    filenames = [f["filename"] for f in files]
    return {
        "number": pr["number"],
        "title": pr["title"],
        "created_at": pr["created_at"],
        "merged_at": pr["merged_at"],
        "opened_before_cutoff": pr["created_at"][:10] < TRAINING_CUTOFF,
        "author_is_bot": pr["user"]["type"] == "Bot",
        "base_sha": pr["base"]["sha"],
        "head_sha": pr["head"]["sha"],
        "merge_commit_sha": pr["merge_commit_sha"],
        "labels": sorted(label["name"] for label in pr.get("labels", [])),
        "files": [
            {
                "filename": f["filename"],
                "status": f["status"],
                "additions": f["additions"],
                "deletions": f["deletions"],
            }
            for f in files
        ],
        "source_change": is_source_change(filenames),
        "changes_tests": any(name.startswith("tests/") for name in filenames),
        "has_change_note": any(name.startswith("CHANGES/") for name in filenames),
    }


def split_pool(numbers: list[int], *, seed: int, sizes: dict[str, int]) -> dict[str, list[int]]:
    """Split pull-request numbers into fixed groups; whatever is left is "scored_no_ai".

    The input is sorted first, so the result depends only on the set of numbers
    and the seed, never on the order they were fetched in.
    """
    needed = sum(sizes.values())
    if needed > len(numbers):
        raise ValueError(f"need {needed} pull requests for the groups, have only {len(numbers)}")
    shuffled = sorted(numbers)
    random.Random(seed).shuffle(shuffled)
    groups: dict[str, list[int]] = {}
    position = 0
    for name, size in sizes.items():
        groups[name] = sorted(shuffled[position : position + size])
        position += size
    groups["scored_no_ai"] = sorted(shuffled[position:])
    return groups

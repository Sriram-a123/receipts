"""List the merged aiohttp pull requests the proof may replay, and record each one.

WHAT this script does
    Finds every pull request merged into aiohttp's master branch between
    1 July 2026 and 27 November 2026, reads each one and its changed files, and
    writes proof/data/pr-pool.json: one record per pull request, built by
    receipts.pool.pool_entry (dates, the commits needed to replay it, changed
    files, and whether it is a source-code change).

WHY it exists
    The proof replays old pull requests and checks Receipts' answers against
    what really happened. The pool must be fixed before any run, so the window
    is fixed too: it starts at the AI's training cutoff (1 July 2026) and ends
    at the commit the copy was taken from (27 November 2026). Re-running the
    script later gives the same pool.

WHY this particular way
    - GitHub's search API finds merged pull requests by date; each pull request
      is then read in full, because the search result lacks the commits and the
      changed files.
    - Read-only GET requests on public data, through receipts.gh. Nothing is
      posted anywhere, and no comment or mention reaches aiohttp.
    - Resumable: pull requests already in the output file are not read again.

EXAMPLE
    uv run python proof/collect_pr_pool.py
    # -> proof/data/pr-pool.json, then run proof/make_split.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from receipts.gh import gh_get
from receipts.pool import pool_entry

REPO = "aio-libs/aiohttp"
WINDOW = "2026-07-01..2026-11-27"
OUTPUT = Path(__file__).parent / "data" / "pr-pool.json"


def main() -> int:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    pool: dict[int, dict] = {}
    if OUTPUT.exists():
        pool = {entry["number"]: entry for entry in json.loads(OUTPUT.read_text())["pull_requests"]}

    query = f"repo:{REPO}+is:pr+is:merged+base:master+merged:{WINDOW}"
    found = gh_get(f"search/issues?q={query}&per_page=100", paginate=True, items_key="items")
    numbers = sorted({item["number"] for item in found})
    print(f"{len(numbers)} pull requests merged into master in {WINDOW}", flush=True)

    for count, number in enumerate(numbers, start=1):
        if number in pool:
            continue
        pr = gh_get(f"repos/{REPO}/pulls/{number}")
        files = gh_get(f"repos/{REPO}/pulls/{number}/files?per_page=100", paginate=True)
        pool[number] = pool_entry(pr, files)
        if count % 25 == 0:
            print(f"  read {count}/{len(numbers)}", flush=True)
            _write(pool)
    _write(pool)
    source = sum(1 for entry in pool.values() if entry["source_change"])
    print(f"done: {len(pool)} pull requests, {source} change aiohttp's Python source", flush=True)
    return 0


def _write(pool: dict[int, dict]) -> None:
    document = {
        "repository": REPO,
        "merged_window": WINDOW,
        "pull_requests": [pool[number] for number in sorted(pool)],
    }
    OUTPUT.write_text(json.dumps(document, indent=1) + "\n")


if __name__ == "__main__":
    sys.exit(main())

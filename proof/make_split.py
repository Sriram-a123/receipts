"""Fix the proof's groups of pull requests, before Receipts runs on any of them.

WHAT this script does
    Reads proof/data/pr-pool.json, keeps the pull requests that change aiohttp's
    Python source, and splits them with a fixed seed (receipts.pool.split_pool):
        tune          10  used to tune Receipts' AI instructions; never scored
        scored_ai     20  the AI parts (written tests, explanations, release notes) are scored here
        scored_no_ai  the rest; the parts without AI (test choice, misses, verdicts) are scored
                      on ALL scored pull requests, since they cost no AI usage
    It also picks 5 of the scored_ai group, with a second fixed seed, for the
    side-by-side comparison with plain Claude; 5 pull requests where aiohttp's
    people decided no note was needed (the no-note group); and 5 of scored_ai
    that get one extra planted bug (the hidden-bug group), each with its own seed.
    The result goes to proof/data/split.json, with the seed, the input and the
    count of pull requests opened before the training cutoff in each group.

WHY it exists
    A score is only honest if the pull requests it is measured on were chosen
    before any result was seen, and never used to adjust Receipts. Committing
    this file to git BEFORE the first run records when the groups were fixed.

WHY this particular way
    - The seeds are fixed numbers written into the file, so anyone can rerun
      this script on the same pool and get exactly the same groups.
    - Pull requests opened before the cutoff (but merged after it) are kept and
      counted, so results can be given with and without them.
    - A pull request that later turns out impossible to replay is reported as
      such in the results; it is never swapped for another one.

EXAMPLE
    uv run python proof/make_split.py
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

from receipts.pool import split_pool

DATA = Path(__file__).parent / "data"
SEED = 20261128
PLAIN_AI_SEED = 20261129
SIZES = {"tune": 10, "scored_ai": 20}
PLAIN_AI_COUNT = 5
# Added 29 Nov 2026, before any run, without changing the groups above (each draw has its own seed):
# the no-note group (page 02: "Does Receipts also know when to write nothing?") from the pull requests
# where aiohttp's people decided no note was needed (the label bot:chronographer:skip, authors not bots),
# and the hidden-bug group (page 02: "Does Receipts write a test that locks the bug in?") from scored_ai.
# 5 each: they use the AI, and the starter plan keeps the AI's groups small.
NO_NOTE_SEED = 20261130
NO_NOTE_COUNT = 5
HIDDEN_BUG_SEED = 20261131
HIDDEN_BUG_COUNT = 5


def main() -> int:
    pool = json.loads((DATA / "pr-pool.json").read_text())["pull_requests"]
    source = sorted(entry["number"] for entry in pool if entry["source_change"])
    groups = split_pool(source, seed=SEED, sizes=SIZES)
    plain_ai = sorted(random.Random(PLAIN_AI_SEED).sample(groups["scored_ai"], PLAIN_AI_COUNT))
    decided_none = sorted(entry["number"] for entry in pool
                          if "bot:chronographer:skip" in entry["labels"] and not entry["author_is_bot"])  # fmt: skip
    no_note = sorted(random.Random(NO_NOTE_SEED).sample(decided_none, NO_NOTE_COUNT))
    hidden_bug = sorted(random.Random(HIDDEN_BUG_SEED).sample(groups["scored_ai"], HIDDEN_BUG_COUNT))
    opened_before = {entry["number"] for entry in pool if entry["opened_before_cutoff"]}

    document = {
        "method": "receipts.pool.split_pool on the sorted source-change pull requests",
        "seed": SEED,
        "sizes": SIZES,
        "plain_ai_seed": PLAIN_AI_SEED,
        "source_change_pull_requests": source,
        "groups": groups,
        "plain_ai_comparison": plain_ai,
        "no_note_seed": NO_NOTE_SEED,
        "no_note": no_note,
        "no_note_pool_size": len(decided_none),
        "hidden_bug_seed": HIDDEN_BUG_SEED,
        "hidden_bug": hidden_bug,
        "opened_before_cutoff_per_group": {
            name: sum(1 for n in numbers if n in opened_before) for name, numbers in groups.items()
        },
    }
    (DATA / "split.json").write_text(json.dumps(document, indent=1) + "\n")
    print(
        f"{len(source)} source-change pull requests -> "
        + ", ".join(f"{name}: {len(numbers)}" for name, numbers in groups.items())
        + f"; plain-AI comparison: {plain_ai}"
    )
    print("opened before the cutoff, per group:", document["opened_before_cutoff_per_group"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

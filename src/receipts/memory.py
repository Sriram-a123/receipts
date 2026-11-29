"""Step 5.5, "Link, remember, and never hide": the failure memory across pull requests (no AI).

WHAT this file does
    - `spent_today` / `add_spend`: the AI money spent per day by all pull
      requests together, so the AI job can stop at the daily limit.
    - `remember(memory, pull, failures, day)`: adds this pull request's failures,
      each reduced to its skeleton (receipts.verdicts.failure_signature: file
      places, numbers and addresses taken out), with its verdict and the day.
    - `seen_elsewhere(memory, signature, pull, day)`: on how many OTHER pull
      requests the same skeleton was seen in the last 7 days, so the comment can
      say "seen on 3 other pull requests this week".

WHY it exists
    A failure that is hitting everyone this week is rarely this pull request's
    fault, and the developer should know that at a glance.

WHY this particular way
    - The memory only adds a count to the comment; it never sets a verdict.
      Verdicts come from runs. So a wrong or planted entry can mislead a count,
      never a verdict (page 02's answer to memory poisoning).
    - It is kept by the publisher, which runs on the main code's side of GitHub,
      so every pull request's publisher can read and extend the same memory.
    - Only what is read is kept: the entries of the last 7 days (the window the
      comment counts over), and the spend of the same 7 days, so a person can
      check a week's AI cost in the same file.
    - At most 2,000 entries are kept, oldest dropped first. Basis: an entry is
      at most about 250 bytes (a signature is cut at 200 characters), so the
      file stays under half a megabyte, which every publisher run downloads and
      saves again.

EXAMPLE
    memory = remember([], 7, [{"test": "t", "verdict": "flaky, known", "failure": "OSError: address in use"}], "2026-11-29")
    seen_elsewhere(memory, failure_signature("OSError: address in use"), 8, "2026-11-30") -> 1
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from receipts.verdicts import failure_signature

WEEK = 7  # page 02: "seen on 3 other pull requests this week"
KEEP_DAYS = WEEK  # only what is read is kept
MAX_ENTRIES = 2000  # see the basis above


def remember(
    memory: list[dict[str, Any]], pull: int, failures: list[dict[str, Any]], day: str
) -> list[dict[str, Any]]:
    oldest = (date.fromisoformat(day) - timedelta(days=KEEP_DAYS)).isoformat()
    kept = [
        m for m in memory if isinstance(m, dict) and str(m.get("day", "")) >= oldest and m.get("pull") != pull
    ]
    seen = set()
    for failure in failures:
        signature = failure_signature(str(failure.get("failure", "")))
        if signature and signature not in seen:
            seen.add(signature)
            kept.append(
                {"signature": signature, "verdict": str(failure.get("verdict", "")), "pull": pull, "day": day}
            )
    return kept[-MAX_ENTRIES:]


def seen_elsewhere(memory: list[dict[str, Any]], signature: str, pull: int, day: str) -> int:
    since = (date.fromisoformat(day) - timedelta(days=WEEK)).isoformat()
    pulls = {m.get("pull") for m in memory if m.get("signature") == signature and m.get("pull") != pull
             and str(m.get("day", "")) >= since}  # fmt: skip
    return len(pulls)


def spent_today(spend: dict[str, Any], day: str) -> float:
    """What the AI work of all pull requests has cost so far today (page 02: a limit for each day)."""
    entries = spend.get(day, {}) if isinstance(spend, dict) else {}
    return (
        float(sum(v for v in entries.values() if isinstance(v, (int, float))))
        if isinstance(entries, dict)
        else 0.0
    )


def add_spend(spend: dict[str, Any], day: str, amount: float, key: str) -> dict[str, Any]:
    """Record one commit's AI cost under its own key, so posting the same commit twice never counts it twice.

    Days older than KEEP_DAYS are dropped.
    """
    oldest = (date.fromisoformat(day) - timedelta(days=KEEP_DAYS)).isoformat()
    kept = {
        d: dict(v)
        for d, v in (spend or {}).items()
        if isinstance(d, str) and d >= oldest and isinstance(v, dict)
    }
    kept.setdefault(day, {})[key] = round(max(0.0, float(amount or 0.0)), 4)
    return kept

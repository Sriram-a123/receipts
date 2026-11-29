"""Page 02's blind judge for release notes: the author's note or Receipts' draft, not knowing which is which.

WHAT this script does
    For every scored pull request where both exist (the author's note, kept
    aside in the "hidden" replay's answer key, and Receipts' drafted note), it
    asks a judge model which of two notes, "A" and "B", tells users better and
    more truly what changed. Which note is A is drawn with a fixed seed per pull
    request, so the judge cannot learn a position, and anyone can redo the draw.
    It writes proof/results/judgments.json and, for the person who checks 30
    pairs by hand (page 02), proof/results/notes-for-a-person.md with the pairs
    unlabelled and the key in a separate file.

WHY this particular way
    - The judge is not the model that wrote the drafts (page 02): the drafts come
      from the small model (settings [ai] small_model), the judge is the writer
      model (settings [ai] writer_model).
    - It makes real calls only with --real-calls, like every AI part of Receipts.
    - The judge sees the pull request's own title and text as the facts, and the
      two notes; never which one a person wrote.

EXAMPLE
    uv run python proof/judge_notes.py                 # lists the pairs it would judge
    uv run python proof/judge_notes.py --real-calls    # judges them
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
RESULTS = HERE / "results"
SEED = 20261201
JUDGE_SCHEMA = {
    "type": "object",
    "properties": {"better": {"type": "string", "enum": ["A", "B"]}, "reason": {"type": "string"}},
    "required": ["better", "reason"],
}
INSTRUCTIONS = (
    "Two release notes were written for the same change. Using only the pull request's title and text as the "
    "facts, say which note tells the project's users better what changed: true to the facts, clear, and "
    "complete without claiming more. Answer A or B, with one sentence of reason."
)


def pairs(results: Path, numbers: list[int]) -> list[dict[str, Any]]:
    """The author's note and Receipts' drafted note, for each pull request that has both."""
    found = []
    for number in numbers:
        hidden = results / f"{number}-hidden"
        notes = sorted((hidden / "answer-key").glob("CHANGES/*.*.*")) if hidden.exists() else []
        think = json.loads((hidden / "receipts-think" / "think.json").read_text()) if (
            hidden / "receipts-think" / "think.json").exists() else {}  # fmt: skip
        draft = (think.get("note") or {}) if isinstance(think, dict) else {}
        if notes and draft.get("status") == "drafted":
            replay = (
                json.loads((hidden / "replay.json").read_text()) if (hidden / "replay.json").exists() else {}
            )
            found.append({"pull": number, "author": notes[0].read_text().strip(), "receipts": draft["text"].strip(),
                          "title": replay.get("title", ""), "text": replay.get("text", "")})  # fmt: skip
    return found


def blind(pair: dict[str, Any]) -> tuple[str, str, bool]:
    """Note A, note B, and whether A is Receipts' draft (a fixed draw per pull request)."""
    receipts_first = random.Random(SEED + pair["pull"]).random() < 0.5
    return (
        (pair["receipts"], pair["author"], True)
        if receipts_first
        else (pair["author"], pair["receipts"], False)
    )


def judge(model: Any, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    judgments = []
    for pair in found:
        note_a, note_b, receipts_is_a = blind(pair)
        answer = model.ask(INSTRUCTIONS, {"pull_request.title": pair["title"], "pull_request.text": pair["text"],
                                          "note A": note_a, "note B": note_b}, JUDGE_SCHEMA)  # fmt: skip
        better = answer.get("better")
        preferred = "receipts" if (better == "A") == receipts_is_a else "author"
        judgments.append(
            {"pull": pair["pull"], "preferred": preferred, "reason": str(answer.get("reason", ""))[:300]}
        )
    return judgments


def sheet_for_a_person(found: list[dict[str, Any]], limit: int = 30) -> tuple[str, dict[str, str]]:
    """Unlabelled pairs for a person to rate, and the key kept apart."""
    lines = ["# Release notes to compare", "", "For each pull request, which note tells users better what changed?",
             "Write A or B after each. The key is in a separate file: open it only afterwards.", ""]  # fmt: skip
    key = {}
    for pair in found[:limit]:
        note_a, note_b, receipts_is_a = blind(pair)
        key[str(pair["pull"])] = "A is Receipts' draft" if receipts_is_a else "B is Receipts' draft"
        lines += [
            f"## Pull request {pair['pull']}",
            "",
            "A:",
            "",
            note_a,
            "",
            "B:",
            "",
            note_b,
            "",
            "Better: ",
            "",
        ]
    return "\n".join(lines), key


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--real-calls", action="store_true", help="allow the judge's real model calls")
    args = parser.parse_args(argv)
    split = json.loads((HERE / "data" / "split.json").read_text())
    found = pairs(RESULTS, split["groups"]["scored_ai"])
    print(f"{len(found)} pairs of notes to judge")
    sheet, key = sheet_for_a_person(found)
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "notes-for-a-person.md").write_text(sheet)
    (RESULTS / "notes-for-a-person-key.json").write_text(json.dumps(key, indent=1) + "\n")
    if not args.real_calls:
        print("(no judge call: add --real-calls)")
        return 0
    from receipts.ai.model import Budget, ClaudeModel
    from receipts.settings import AISettings

    ai = AISettings()
    judge_model = ClaudeModel(model=ai.writer_model, max_budget_usd=0.5, allow_real_calls=True,
                              budget=Budget(limit_usd=0.5 * max(1, len(found))))  # fmt: skip
    judgments = judge(judge_model, found)
    preferred = sum(1 for j in judgments if j["preferred"] == "receipts")
    result = {"judgments": judgments, "receipts_preferred": f"{preferred} of {len(judgments)}",
              "pass_mark": "the draft is preferred at least four times in ten",
              "met": preferred >= 0.4 * len(judgments) if judgments else None}  # fmt: skip
    (RESULTS / "judgments.json").write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "judgments"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

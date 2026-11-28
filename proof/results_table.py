"""Write the proof's results table into the README, from proof/results/scores.json.

WHAT this script does
    Replaces the part of README.md between the two markers
        <!-- proof-results:start -->  and  <!-- proof-results:end -->
    with a table of the numbers proof/score.py worked out, and the pass marks.
    With no results yet, the table says so, and why.

WHY it exists
    The README's numbers must come from the saved runs by script, never by hand.

EXAMPLE
    uv run python proof/score.py && uv run python proof/results_table.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
README = HERE.parent / "README.md"
START, END = "<!-- proof-results:start -->", "<!-- proof-results:end -->"


def table(scores: dict | None) -> str:
    if not scores or not scores.get("totals", {}).get("replayed"):
        return (
            "No results yet. The proof runs after the way to test the AI parts with Claude is agreed;"
            " the groups of pull requests were fixed before any run (`proof/data/split.json`)."
        )
    totals, marks = scores["totals"], scores.get("pass_marks", {})
    rows = [
        ("Pull requests replayed", str(totals["replayed"])),
        ("Failures of the full run also found by the chosen tests", totals["failures_found_by_chosen"]),
        ("Misses", str(len(totals["misses"])) + ("" if not totals["misses"] else f": {totals['misses']}")),
        ("Share of tests not run", f"{totals['tests_saved_share']:.0%}" if totals["tests_saved_share"] is not None else "-"),
        ("Gap closed by the written tests (median)", "-" if totals["planted_gap_closed_median"] is None
         else f"{totals['planted_gap_closed_median']:.0%}"),
        ("Note or no note, as the authors decided", totals.get("note_agreement") or "-"),
        ("Not replayed (reported, never swapped)", ", ".join(map(str, totals["not_replayed"])) or "none"),
    ]  # fmt: skip
    lines = ["| Measure | Result |", "|---|---|", *(f"| {a} | {b} |" for a, b in rows), "", "Pass marks:"]
    lines += [f"- {name}: {'passed' if ok else 'not met' if ok is False else 'not measured yet'}"
              for name, ok in marks.items()]  # fmt: skip
    return "\n".join(lines)


def write(readme: Path = README, scores_file: Path = HERE / "results" / "scores.json") -> str:
    text = readme.read_text()
    scores = json.loads(scores_file.read_text()) if scores_file.exists() else None
    block = f"{START}\n{table(scores)}\n{END}"
    if START in text and END in text:
        text = text[: text.index(START)] + block + text[text.index(END) + len(END) :]
    else:
        text = text.rstrip("\n") + f"\n\n## The proof's results\n\n{block}\n"
    readme.write_text(text)
    return block


if __name__ == "__main__":
    print(write())
    sys.exit(0)

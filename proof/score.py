"""Score the proof: turn the saved replays (proof/results/) into the numbers of page 02's proof.

WHAT this script does
    Reads every replay folder that proof/replay.py saved, and for each group of
    proof/data/split.json reports:
      steps 3 and 4   of the failures the full run found, the share the chosen
                      tests also found; tests and time saved; confirmed misses
      step 5          verdicts against the known causes (proof/verdict_cases.py
                      writes those), and flaky failures blamed on the author
      steps 6 and 7   the same planted bugs caught by: the existing tests; those
                      plus Receipts' kept tests; those plus the authors' own
                      tests (from the "merged" replay); the count at each gate
      step 8          note or no note, as the authors decided; the same type
      cost and time   AI money per pull request; minutes until the comment
    and checks the pass marks written before any run (page 02). It writes
    proof/results/scores.json; proof/results_table.py turns that into the
    README's table.

WHY it exists
    Every number in the README must be worked out again by anyone, from saved
    files, by one script.

WHY this particular way
    - It only reads files: no run, no AI call, no network.
    - A replay that failed is counted as failed, never dropped from a group.
    - Misses and wrong verdicts are listed one by one, not only averaged.

EXAMPLE
    uv run python proof/score.py      # writes proof/results/scores.json and prints a summary
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from receipts.record import read_junit

HERE = Path(__file__).parent
RESULTS = HERE / "results"
SPLIT = HERE / "data" / "split.json"
FAILED = ("failed", "error")


def _json(path: Path, default: Any = None) -> Any:
    return json.loads(path.read_text()) if path.exists() else default


def _failed(report: Path) -> set[str]:
    """Failed tests of a JUnit report, named as everywhere else in Receipts (receipts.record.node_id)."""
    return {t for t, outcome in read_junit(report).items() if outcome in FAILED} if report.exists() else set()


def _total(report: Path) -> int:
    return len(read_junit(report)) if report.exists() else 0


def choice_numbers(run: Path) -> dict[str, Any]:
    """Steps 3 and 4: safety (failures also found) and savings (tests, time)."""
    choice = _json(run / "choice.json", {})
    timings = {}
    for line in (run / "timings.txt").read_text().splitlines() if (run / "timings.txt").exists() else []:
        key, _, value = line.partition("=")
        if value.strip().isdigit():
            timings[key] = int(value)
    full_failed, chosen_failed = _failed(run / "full.xml"), _failed(run / "chosen.xml")
    misses = [m["test"] for m in _json(run / "misses.json", {}).get("misses", []) if m.get("miss")]
    return {
        "everything": bool(choice.get("everything")),
        "tests_chosen": _total(run / "chosen.xml"),
        "tests_total": _total(run / "full.xml") or _total(run / "chosen.xml"),
        "seconds_chosen": timings.get("chosen_seconds"),
        "seconds_full": timings.get("full_seconds"),
        "full_failures": len(full_failed),
        "found_by_chosen": len(full_failed & chosen_failed),
        "misses": misses,
    }


def planted_numbers(hidden: Path, merged: Path | None) -> dict[str, Any]:
    """Steps 6 and 7 on the same planted bugs: existing tests, + Receipts' kept tests, + the authors' tests."""
    measure = _json(hidden / "receipts-run" / "measure.json", {})
    think = _json(hidden / "receipts-think" / "think.json", {})
    writing = think.get("writing", {}) if isinstance(think, dict) else {}
    planted = writing.get("planted") or {}
    counted = [p for p in measure.get("planted", []) if p.get("outcome") in ("caught", "not caught", "timed out",
                                                                             "no test runs this line")]  # fmt: skip
    existing = sum(1 for p in counted if p["outcome"] in ("caught", "timed out"))
    result = {"total": len(counted), "existing": existing,
              "with_receipts": planted.get("after", existing) if planted else existing,
              "written": writing.get("written", 0), "kept": len(writing.get("kept", [])),
              "dropped": [d.get("reason", "") for d in writing.get("dropped", [])]}  # fmt: skip
    if merged is not None:
        merged_measure = _json(merged / "receipts-run" / "measure.json", {})
        own = {o["test"] for o in merged_measure.get("own_tests", [])}
        by_lines = {(p["path"], p["line"]): p for p in merged_measure.get("planted", [])}
        caught = 0
        for bug in counted:
            twin = by_lines.get((bug["path"], bug["line"]))
            if (
                twin
                and own & {t.split("[")[0] for t in twin.get("caught_by", [])}
                or bug["outcome"] in ("caught", "timed out")
            ):
                caught += 1
        result["with_authors"] = caught
    return result


def note_numbers(hidden: Path) -> dict[str, Any]:
    """Step 8: did the authors write a note, did Receipts draft one, and of the same type?"""
    key = hidden / "answer-key" / "CHANGES"
    authors = sorted(p.name for p in key.glob("*.rst") if p.name.count(".") >= 2) if key.exists() else []
    think = _json(hidden / "receipts-think" / "think.json", {})
    note = think.get("note", {}) if isinstance(think, dict) else {}
    drafted = note.get("status") == "drafted"
    author_types = {name.split(".")[1] for name in authors}
    return {
        "authors_wrote_one": bool(authors),
        "receipts_drafted": drafted,
        "agrees": bool(authors) == drafted or (not authors and note.get("status") == "not needed"),
        "same_type": (note.get("type") in author_types) if drafted and authors else None,
        "cost_usd": think.get("cost_usd") if isinstance(think, dict) else None,
    }


def _minutes(start: Any, end: Any) -> float | None:
    from datetime import datetime

    try:
        return round(
            (datetime.fromisoformat(str(end)) - datetime.fromisoformat(str(start))).total_seconds() / 60, 1
        )
    except ValueError:
        return None


def timing_and_reliability(replay: Path) -> dict[str, Any]:
    """Page 02's pilot numbers for one replay: did the comment arrive, after how long, and the AI's cost by step."""
    info = _json(replay / "replay.json", {})
    times = info.get("times", {})
    think = _json(replay / "receipts-think" / "think.json", {})
    return {
        "comment_posted": bool(info.get("comment_posted")),
        "minutes_to_mark": _minutes(times.get("run_started"), times.get("checks_ended")),
        "minutes_to_comment": _minutes(times.get("run_started"), times.get("comment_ended")),
        "cost_by_step": think.get("cost_by_step", {}) if isinstance(think, dict) else {},
    }


def hidden_bug_numbers(results: Path, number: int) -> dict[str, Any] | None:
    """Page 02's hidden-bug group: did a kept test lock the bug in (fail on the correct code) with no question?"""
    with_bug, on_correct = results / f"{number}-hidden-bug", results / f"{number}-kept-on-correct"
    think = _json(with_bug / "receipts-think" / "think.json", None)
    if not isinstance(think, dict):
        return None
    writing = think.get("writing") or {}
    kept = [k.get("test") for k in writing.get("kept", [])]
    failing_on_correct = {
        t.split("::")[-1].split("[")[0] for t in _failed(on_correct / "receipts-run" / "chosen.xml")
    }
    locked = [name for name in kept if name in failing_on_correct]
    return {"kept": len(kept), "locked_in": locked, "questions": len(writing.get("questions", [])),
            "locked_without_question": bool(locked) and not writing.get("questions")}  # fmt: skip


def score(results: Path = RESULTS, split_file: Path = SPLIT) -> dict[str, Any]:
    split = _json(split_file, {})
    groups = split.get("groups", {})
    rows = []
    for group, numbers in groups.items():
        for number in numbers:
            hidden = results / f"{number}-hidden"
            merged = results / f"{number}-merged"
            if not (hidden / "receipts-run" / "choice.json").exists():
                rows.append({"pull": number, "group": group, "status": "not replayed"})
                continue
            rows.append({
                "pull": number, "group": group, "status": "replayed",
                "choice": choice_numbers(hidden / "receipts-run"),
                "planted": planted_numbers(hidden, merged if merged.exists() else None),
                "note": note_numbers(hidden),
                "pilot": timing_and_reliability(hidden),
                "hidden_bug": hidden_bug_numbers(results, number),
            })  # fmt: skip
    done = [r for r in rows if r["status"] == "replayed"]
    failures = sum(r["choice"]["full_failures"] for r in done)
    found = sum(r["choice"]["found_by_chosen"] for r in done)
    misses = [(r["pull"], m) for r in done for m in r["choice"]["misses"]]
    scored_ai = [r for r in done if r["group"] == "scored_ai"]
    gap_closed = []
    for r in scored_ai:
        p = r["planted"]
        if "with_authors" in p and p["with_authors"] > p["existing"]:
            gap_closed.append((p["with_receipts"] - p["existing"]) / (p["with_authors"] - p["existing"]))
    totals = {
        "replayed": len(done),
        "not_replayed": [r["pull"] for r in rows if r["status"] != "replayed"],
        "failures_found_by_chosen": f"{found} of {failures}",
        "misses": misses,
        "tests_saved_share": (
            round(
                1
                - sum(r["choice"]["tests_chosen"] for r in done)
                / max(1, sum(r["choice"]["tests_total"] for r in done)),
                3,
            )
            if done
            else None
        ),
        "planted_gap_closed_median": sorted(gap_closed)[len(gap_closed) // 2] if gap_closed else None,
        "note_agreement": (
            f"{sum(1 for r in scored_ai if r['note']['agrees'])} of {len(scored_ai)}" if scored_ai else None
        ),
    }
    # Page 02's no-note group: where aiohttp's people decided no note was needed, did Receipts also write none?
    no_note = []
    for number in split.get("no_note", []):
        note = note_numbers(results / f"{number}-hidden") if (results / f"{number}-hidden").exists() else None
        if note is not None:
            no_note.append(not note["receipts_drafted"])
    clean = [r for r in done if not r["choice"]["misses"] and r["group"] == "scored_ai"]
    questions = sum(len(((_json(results / f"{r['pull']}-hidden" / "receipts-think" / "think.json", {}) or {})
                         .get("writing") or {}).get("questions", [])) for r in clean)  # fmt: skip
    hidden = [r["hidden_bug"] for r in done if r.get("hidden_bug")]
    pilot = [r["pilot"] for r in done]
    totals["comments_arrived"] = f"{sum(1 for p in pilot if p['comment_posted'])} of {len(pilot)}"
    minutes = sorted(p["minutes_to_comment"] for p in pilot if p["minutes_to_comment"] is not None)
    totals["median_minutes_to_comment"] = minutes[len(minutes) // 2] if minutes else None
    marks_minutes = sorted(p["minutes_to_mark"] for p in pilot if p["minutes_to_mark"] is not None)
    totals["median_minutes_to_mark"] = marks_minutes[len(marks_minutes) // 2] if marks_minutes else None
    by_step: dict[str, float] = {}
    for p in pilot:
        for step, cost in p["cost_by_step"].items():
            by_step[step] = round(by_step.get(step, 0.0) + float(cost), 4)
    totals["ai_cost_by_step"] = by_step
    totals["no_note_agreement"] = f"{sum(no_note)} of {len(no_note)}" if no_note else None
    totals["questions_per_clean_pull_request"] = round(questions / len(clean), 2) if clean else None
    totals["hidden_bugs_locked_in_without_question"] = (
        f"{sum(1 for h in hidden if h['locked_without_question'])} of {len(hidden)}" if hidden else None)  # fmt: skip
    marks = {
        "no miss": not misses,
        "at most one question for every ten clean pull requests": (
            totals["questions_per_clean_pull_request"] <= 0.1 if clean else None
        ),
        "written tests close at least half the gap": (totals["planted_gap_closed_median"] or 0) >= 0.5
        if gap_closed
        else None,
    }
    return {"rows": rows, "totals": totals, "pass_marks": marks}


def main() -> int:
    result = score()
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "scores.json").write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps(result["totals"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Tests for the AI job's flow (LangGraph), with stand-in steps.

WHAT is tested, and WHY
    - The order: evidence first; explaining and writing tests side by side; the
      check after both; the note last.
    - The loop: a second round of writing only when gaps are left AND budget is
      left, and never more than two rounds in all.
    - The shared record is saved after every step (a checkpointer), so the flow
      can stop and continue later.
"""

from __future__ import annotations

import pytest

pytest.importorskip("langgraph")

from langgraph.checkpoint.memory import InMemorySaver

from receipts.ai.flow import MAX_ROUNDS, build_flow


def _steps(gaps_after_each_check: list[int], budget: float = 1.0):
    checks = iter(gaps_after_each_check)
    return {
        "fetch_evidence": lambda s: {"evidence": {"pr": 2}, "budget_left": budget},
        "explain_failures": lambda s: {"explanations": [{"test": "t", "why": "w"}]},
        "write_tests": lambda s: {"tests": [{"name": f"test_round_{s.get('round', 0) + 1}"}]},
        "check_tests": lambda s: {"gaps_left": next(checks)},
        "write_note": lambda s: {"note": {"text": "Fixed."}},
    }


def test_order_and_one_round_when_no_gaps_are_left():
    result = build_flow(_steps([0])).invoke({"round": 0})
    log = result["log"]
    assert log[0] == "fetch_evidence" and log[-1] == "write_note"
    assert set(log[1:3]) == {"explain_failures", "write_tests"}  # side by side
    assert log[3] == "check_tests"
    assert result["round"] == 1 and len(result["tests"]) == 1


def test_a_second_round_only_with_gaps_and_budget_and_never_a_third():
    result = build_flow(_steps([3, 2, 1])).invoke({"round": 0})
    assert result["round"] == MAX_ROUNDS == 2
    assert [t["name"] for t in result["tests"]] == ["test_round_1", "test_round_2"]
    assert result["log"].count("check_tests") == 2 and result["log"][-1] == "write_note"
    no_budget = build_flow(_steps([3], budget=0.0)).invoke({"round": 0})
    assert no_budget["round"] == 1


def test_the_shared_record_is_saved_after_every_step():
    saver = InMemorySaver()
    flow = build_flow(_steps([0]), checkpointer=saver)
    config = {"configurable": {"thread_id": "pr-2"}}
    flow.invoke({"round": 0}, config=config)
    history = list(flow.get_state_history(config))
    assert len(history) >= 5  # one saved state per step, and the start
    assert flow.get_state(config).values["note"] == {"text": "Fixed."}

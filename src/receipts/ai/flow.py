"""The AI job's flow, run by LangGraph: which AI step runs when.

WHAT this file does
    `build_flow(steps)` returns a LangGraph graph with these steps (nodes):

        fetch_evidence ─┬─> explain_failures ─┐
                        └─> write_tests ──────┴─> check_tests ─┬─> write_more_tests ─> check_tests
                                                               │   (gaps left and budget left; at most 2 rounds)
                                                               └─> write_note ─> finish

    - fetch_evidence: gathers the material for every AI step (the RAG part).
    - explain_failures (step 5.4) and write_tests (step 7) run side by side.
    - check_tests: the gates run the written tests; if gaps remain and the
      budget allows, one more round of writing, never more than two rounds.
    - write_note (step 8), then finish.
    Each step is a plain function given in `steps`, so the flow can be tested
    with stand-ins and the real steps are plugged in by the AI job.

WHY LangGraph here (and not for all ten steps)
    Only the AI steps live in this job; the other steps run in other jobs, on
    other machines, for safety (the job that runs a pull request's code never
    holds the model key). Inside this job, LangGraph gives three things ready-
    made: two steps side by side, a loop with a limit, and a shared record of
    the evidence and results saved after every step (a checkpointer), so the
    flow can stop and continue later, which the AI steps for strangers' pull
    requests will need. Plain Python could do all three; this has them built in.

EXAMPLE
    flow = build_flow(steps)
    result = flow.invoke({"round": 0}, config={"configurable": {"thread_id": "pr-2"}})
"""

from __future__ import annotations

import operator
from collections.abc import Callable
from typing import Annotated, Any, TypedDict

MAX_ROUNDS = 2  # page 02, 7.3: one more round at most; a project may change it in settings [ai] rounds


class FlowState(TypedDict, total=False):
    evidence: dict[str, Any]
    explanations: list[dict[str, Any]]
    tests: Annotated[list[dict[str, Any]], operator.add]  # each writing round adds its candidate tests
    writing: dict[
        str, Any
    ]  # step 7's results so far: kept, dropped, the "before and after" table, a question
    gaps_left: int
    budget_left: float
    round: int
    note: dict[str, Any]
    log: Annotated[list[str], operator.add]  # which steps ran, in order


Step = Callable[[FlowState], dict[str, Any]]


def build_flow(steps: dict[str, Step], *, checkpointer: Any = None, max_rounds: int = MAX_ROUNDS) -> Any:
    """The compiled graph. `steps` holds the five step functions by name; `max_rounds` is settings [ai] rounds."""
    from langgraph.graph import END, START, StateGraph  # the optional "ai" group

    def logged(name: str) -> Step:
        def run(state: FlowState) -> dict[str, Any]:
            update = dict(steps[name](state))
            update["log"] = [name]
            return update

        return run

    def write_tests(state: FlowState) -> dict[str, Any]:
        update = dict(steps["write_tests"](state))
        update["round"] = state.get("round", 0) + 1
        update["log"] = ["write_tests"]
        return update

    def after_check(state: FlowState) -> str:
        more = state.get("gaps_left", 0) > 0 and state.get("budget_left", 0) > 0
        return "write_more_tests" if more and state.get("round", 0) < max_rounds else "write_note"

    graph = StateGraph(FlowState)
    graph.add_node("fetch_evidence", logged("fetch_evidence"))
    graph.add_node("explain_failures", logged("explain_failures"))
    graph.add_node("write_tests", write_tests)
    # The second round is its own node: the first "check_tests" waits for BOTH first steps (explain and write),
    # and explaining runs only once, so a loop back into "write_tests" would leave the check waiting forever.
    graph.add_node("write_more_tests", write_tests)
    graph.add_node("check_tests", logged("check_tests"))
    graph.add_node("write_note", logged("write_note"))
    graph.add_edge(START, "fetch_evidence")
    graph.add_edge("fetch_evidence", "explain_failures")
    graph.add_edge("fetch_evidence", "write_tests")
    graph.add_edge(["explain_failures", "write_tests"], "check_tests")
    graph.add_conditional_edges(
        "check_tests", after_check, {"write_more_tests": "write_more_tests", "write_note": "write_note"}
    )
    graph.add_edge("write_more_tests", "check_tests")
    graph.add_edge("write_note", END)
    return graph.compile(checkpointer=checkpointer)

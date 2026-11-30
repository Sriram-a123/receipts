"""Step 7.2's agent: Claude, through the Claude Agent SDK, with Receipts' five tools and nothing else.

WHAT this file does
    - `mcp_tools(workspace)`: the five tools of receipts.ai.workspace, wrapped
      as MCP tools (the standard way of handing tools to an AI model), served
      from inside this process.
    - `ClaudeAgent.write(instructions, material, workspace)`: one round of
      writing. Claude reads the material, then works in turns, calling the five
      tools, until it stops or hits a limit: 25 turns, the money left in the
      pull request's budget, or 8 minutes.
    - `StandInAgent`: calls the tools in a scripted order, for tests. No model.

WHY this particular way (page 02, "The lock on the AI agent")
    - All of Claude Code's built-in tools are removed (`tools=[]` switches them
      all off, by the SDK's own rule), so the five tools here are its only
      powers. There is no command line.
    - permission_mode "dontAsk": anything not allowed is refused without asking
      anyone; setting_sources is empty, so no settings, hooks or instructions
      are loaded from any folder; the working folder is an empty temporary one,
      so the project is reachable only through "read a file".
    - The tools run the slow work (box runs) in a worker thread, so the SDK's
      connection to Claude Code keeps flowing while a check runs.
    - Real calls are refused unless allowed (his decision of 28 Nov 2026).

EXAMPLE
    agent = ClaudeAgent(model="claude-opus-5-5", budget=budget, allow_real_calls=False)
    agent.write("Write tests for the gaps.", material, workspace)  -> raises ModelError (calls are off)
"""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import dataclass, field
from typing import Any, Protocol

from receipts.ai.model import Budget, ModelError, build_prompt, reported_cost
from receipts.ai.workspace import Workspace

SERVER = "receipts"
TOOL_NAMES = ["read_file", "search_code", "list_gaps", "add_test", "check"]
ALLOWED_TOOLS = [f"mcp__{SERVER}__{name}" for name in TOOL_NAMES]
MAX_TURNS = 25  # page 02, 7.2
SECONDS = 480  # page 02, 7.2: 8 minutes
SYSTEM = (
    "You write pytest tests for one pull request of a Python project. You can act only through five tools: "
    "read_file, search_code, list_gaps, add_test and check. You cannot run commands, change the project's "
    "code, or change an existing test. Write each test in the style of the project's existing tests. Stop when "
    "every gap is closed or when you cannot make progress."
)


class Agent(Protocol):
    def write(self, instructions: str, material: dict[str, Any], workspace: Workspace) -> dict[str, Any]: ...


def mcp_tools(workspace: Workspace) -> list[Any]:
    """The five tools as MCP tools of an in-process server (the SDK's `tool` decorator)."""
    from claude_agent_sdk import tool  # the optional "ai" group

    async def call(function: Any, *args: Any) -> dict[str, Any]:
        try:
            text = await asyncio.to_thread(function, *args)
        except ValueError as error:
            return {"content": [{"type": "text", "text": f"refused: {error}"}], "is_error": True}
        return {"content": [{"type": "text", "text": text}]}

    @tool(
        "read_file",
        "Read a file of the project, with line numbers; give start and end to read part of a long file.",
        {"type": "object", "properties": {"path": {"type": "string"}, "start": {"type": "integer"},
                                          "end": {"type": "integer"}}, "required": ["path"]},
    )  # fmt: skip
    async def read_file(args: dict[str, Any]) -> dict[str, Any]:
        return await call(workspace.read_file, args["path"], int(args.get("start") or 1), args.get("end"))

    @tool("search_code", "Find a plain piece of text in the project's Python files.", {"text": str})
    async def search_code(args: dict[str, Any]) -> dict[str, Any]:
        return await call(workspace.search_code, args["text"])

    @tool("list_gaps", "List the gaps still open: planted bugs, unrun lines, unproven claims.", {})
    async def list_gaps(args: dict[str, Any]) -> dict[str, Any]:
        return await call(workspace.list_gaps)

    @tool(
        "add_test",
        "Add one pytest test function to a copy of an existing test file. Give its code (one function, "
        "imports inside it), one sentence saying what it pins down, and the id of the gap or claim it targets. "
        "Adding a test with the name of one you wrote before replaces it.",
        {"type": "object", "properties": {"file": {"type": "string"}, "code": {"type": "string"},
                                          "pins_down": {"type": "string"}, "target": {"type": "string"}},
         "required": ["file", "code", "pins_down"]},
    )  # fmt: skip
    async def add_test(args: dict[str, Any]) -> dict[str, Any]:
        return await call(
            workspace.add_test, args["file"], args["code"], args["pins_down"], args.get("target", "")
        )

    @tool("check", "Run the tests you wrote, on the new and the old code, and see which gaps they close.", {})
    async def check(args: dict[str, Any]) -> dict[str, Any]:
        return await call(workspace.check)

    return [read_file, search_code, list_gaps, add_test, check]


@dataclass
class ClaudeAgent:
    model: str
    budget: Budget
    allow_real_calls: bool = False
    max_turns: int = MAX_TURNS
    seconds: int = SECONDS

    def write(self, instructions: str, material: dict[str, Any], workspace: Workspace) -> dict[str, Any]:
        if not self.allow_real_calls:
            raise ModelError("real model calls are switched off until the way to test them is agreed")
        allowed_spend = self.budget.hold(self.budget.limit_usd)  # all that this step may hold now
        if allowed_spend <= 0:
            raise ModelError("the pull request's AI budget is spent")
        cost: float | None = None  # unknown until the session ends: counted as all it held, never less
        try:
            outcome = asyncio.run(
                asyncio.wait_for(self._run(build_prompt(instructions, material), workspace, allowed_spend),
                                 timeout=self.seconds)
            )  # fmt: skip
            cost = outcome["cost_usd"]
            return outcome
        except TimeoutError:
            return {"stopped": f"time limit of {self.seconds} s", "turns": None, "cost_usd": None}
        except ModelError:
            raise
        except Exception as error:  # the SDK, its process or the network: the step records "not run"
            # What Claude Code reported the session cost, when it reported a result.
            cost = reported_cost(error)
            raise ModelError(
                f"the writing session failed ({type(error).__name__}: {str(error)[:200]})"
            ) from error
        finally:
            self.budget.settle(allowed_spend, cost)

    async def _run(self, prompt: str, workspace: Workspace, allowed_spend: float) -> dict[str, Any]:
        from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, create_sdk_mcp_server, query

        server = create_sdk_mcp_server(name=SERVER, version="1.0.0", tools=mcp_tools(workspace))
        result = None
        with tempfile.TemporaryDirectory() as empty_folder:
            options = ClaudeAgentOptions(
                model=self.model,
                system_prompt=SYSTEM,
                tools=[],  # every built-in tool of Claude Code off (the SDK's rule for an empty list)
                allowed_tools=ALLOWED_TOOLS,  # only the five tools of the "receipts" MCP server
                permission_mode="dontAsk",  # anything else is refused without asking anyone
                setting_sources=[],
                cwd=empty_folder,
                max_turns=self.max_turns,
                max_budget_usd=allowed_spend,
                mcp_servers={SERVER: server},
            )
            async for message in query(prompt=prompt, options=options):
                if isinstance(message, ResultMessage):
                    result = message
        if result is None:
            raise ModelError("the agent ended without a result")
        return {"stopped": result.subtype, "turns": result.num_turns, "cost_usd": result.total_cost_usd}


@dataclass
class StandInAgent:
    """For tests: each round is a list of (tool, arguments) calls made on the workspace, in order."""

    rounds: list[list[tuple[str, dict[str, Any]]]]
    prompts: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)

    def write(self, instructions: str, material: dict[str, Any], workspace: Workspace) -> dict[str, Any]:
        self.prompts.append(build_prompt(instructions, material))
        if not self.rounds:
            raise ModelError("the stand-in agent has no round left")
        for name, arguments in self.rounds.pop(0):
            self.outputs.append(getattr(workspace, name)(**arguments))
        return {"stopped": "success", "turns": len(self.outputs), "cost_usd": 0.0}

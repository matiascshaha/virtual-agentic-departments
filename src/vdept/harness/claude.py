"""Claude Agent SDK harness: built-in file, shell and git tools, MCP and skills, with the
department's built-in tools served in-process.

Each task runs with a hard dollar cap (max_budget_usd) and a timeout. Sessions go to the
session store and are resumed on the next task for the same job.
"""

from __future__ import annotations

import asyncio
from typing import Any

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKError,
    ResultMessage,
    create_sdk_mcp_server,
    query,
    tool,
)

from ..backends.sessions import BlobSessionStore
from ..commons.fetch import claude_grants
from .base import Answer, HarnessRequest, HarnessResult, Question, ToolError, ToolSpec

SERVER = "vdept"
BUILTIN_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "TodoWrite"]
READ_ONLY_TOOLS = ["Read", "Glob", "Grep"]
NO_GITHUB_TOKEN = {"GH_TOKEN": "", "GITHUB_TOKEN": ""}
WEB_TOOLS = ["WebFetch", "WebSearch"]  # built into the SDK; an agent opts in with `web: true`


def allowed_tools(request: HarnessRequest, plugin_servers: list[str]) -> list[str]:
    web = WEB_TOOLS if request.agent.header.web else []
    return BUILTIN_TOOLS + web + [f"mcp__{SERVER}__{t.name}" for t in request.tools] + plugin_servers


def _sdk_tool(spec: ToolSpec):
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        try:
            text = await spec.handler(args)
        except ToolError as e:
            return {"content": [{"type": "text", "text": str(e)}], "is_error": True}
        return {"content": [{"type": "text", "text": text}]}

    return tool(spec.name, spec.description, spec.schema)(handler)


class ClaudeHarness:
    def __init__(self, session_store: BlobSessionStore):
        self.session_store = session_store

    async def run(self, request: HarnessRequest) -> HarnessResult:
        header = request.agent.header
        server = create_sdk_mcp_server(SERVER, tools=[_sdk_tool(t) for t in request.tools])
        plugin_skills: list[str] = []
        plugin_servers: list[str] = []
        for plugin in request.plugins:
            skills, servers = claude_grants(plugin)
            plugin_skills += skills
            plugin_servers += servers
        options = ClaudeAgentOptions(
            system_prompt=request.system_prompt,
            model=header.model,
            effort=header.effort,
            cwd=str(request.cwd),
            mcp_servers={SERVER: server},
            allowed_tools=allowed_tools(request, plugin_servers),
            skills=plugin_skills if request.plugins else None,
            permission_mode="dontAsk",
            max_budget_usd=request.max_budget_usd,
            session_store=self.session_store,
            resume=request.session_id if request.resume else None,
            session_id=None if request.resume else request.session_id,
            setting_sources=[],
            env=request.env,
            plugins=[{"type": "local", "path": str(p)} for p in request.plugins],
        )
        result = await _last_result(request.prompt, options, request.timeout_s)
        if isinstance(result, str):
            return HarnessResult(text="", is_error=True, error=result)
        cost = result.total_cost_usd or 0.0
        if result.is_error:
            detail = "; ".join(result.errors or []) or result.subtype
            return HarnessResult(text=result.result or "", cost_usd=cost, is_error=True, error=detail)
        return HarnessResult(text=result.result or "", cost_usd=cost)

    async def ask(self, question: Question) -> Answer:
        options = ClaudeAgentOptions(
            system_prompt=question.system_prompt,
            model=question.model,
            effort=question.effort,
            cwd=str(question.cwd),
            tools=READ_ONLY_TOOLS,
            permission_mode="dontAsk",
            max_budget_usd=question.max_budget_usd,
            setting_sources=[],
            verbatim_prompts=True,
            output_format={"type": "json_schema", "schema": question.answer_schema},
            env=NO_GITHUB_TOKEN,
        )
        result = await _last_result(question.prompt, options, question.timeout_s)
        if isinstance(result, str):
            return Answer(None, None, result)
        cost = result.total_cost_usd or 0.0
        if result.is_error or result.structured_output is None:
            return Answer(None, cost, "; ".join(result.errors or []) or f"no answer ({result.subtype})")
        return Answer(result.structured_output, cost)


async def _last_result(prompt: str, options: ClaudeAgentOptions, timeout_s: float) -> ResultMessage | str:
    """The run's result, or what went wrong."""
    result: ResultMessage | None = None
    try:
        async with asyncio.timeout(timeout_s):
            async for message in query(prompt=prompt, options=options):
                if isinstance(message, ResultMessage):
                    result = message
    except TimeoutError:
        return f"timed out after {timeout_s:.0f}s"
    except ClaudeSDKError as e:
        return result if result and result.is_error else f"{type(e).__name__}: {e}"
    return result or "the agent ended without a result"

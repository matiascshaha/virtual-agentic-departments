"""Claude Agent SDK harness: built-in file, shell and git tools, MCP and skills, with the
department's built-in tools served in-process.

Each task runs with a hard dollar cap (max_budget_usd) and a timeout. Sessions go to the
session store after every model turn, and are resumed after a crash and on the next task for the same job.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKError,
    HookMatcher,
    MirrorErrorMessage,
    RateLimitEvent,
    ResultMessage,
    create_sdk_mcp_server,
    query,
    tool,
)

from ..department.mcp_servers import OWN_SERVER, McpServer
from ..github_app import TOKEN_FILE
from ..records.sessions import AgentSession
from .base import Answer, HarnessRequest, HarnessResult, PlanLimit, Question, ToolError, ToolSpec

log = logging.getLogger("vdept")

SERVER = OWN_SERVER
BUILTIN_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "TodoWrite"]
READ_ONLY_TOOLS = ["Read", "Glob", "Grep"]
NO_GITHUB_TOKEN = {"GH_TOKEN": "", "GITHUB_TOKEN": "", TOKEN_FILE: ""}
MAIL_EVENTS = ("PostToolUse", "PostToolUseFailure", "Stop")
MOST_BYTES = (
    100 * 1024 * 1024
)  # in one message from Claude Code; it can hold a whole file twice, and the SDK's 1 MB is less than a screenshot
WEB_TOOLS = ["WebFetch", "WebSearch"]  # built into the SDK; an agent opts in with `web: true`


def allowed_tools(request: HarnessRequest) -> list[str]:
    web = WEB_TOOLS if request.agent.header.web else []
    return (
        BUILTIN_TOOLS
        + web
        + [f"mcp__{SERVER}__{t.name}" for t in request.tools]
        + [f"mcp__{name}" for name in request.agent.header.mcp_servers]
    )


def _sdk_tool(spec: ToolSpec):
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        try:
            text = await spec.handler(args)
        except ToolError as e:
            return {"content": [{"type": "text", "text": str(e)}], "is_error": True}
        return {"content": [{"type": "text", "text": text}]}

    return tool(spec.name, spec.description, spec.schema)(handler)


def _mail_hooks(request: HarnessRequest) -> dict[str, list[HookMatcher]] | None:
    """Show the agent new mail after each tool call. Mail found when it is about to stop keeps it going."""
    new_mail = request.new_mail
    if new_mail is None:
        return None

    async def show_mail(hook_input: Any, _tool_use_id: str | None, _context: Any) -> dict[str, Any]:
        mail = await new_mail()
        if not mail:
            return {}
        return {"hookSpecificOutput": {"hookEventName": hook_input["hook_event_name"], "additionalContext": mail}}

    return {event: [HookMatcher(hooks=[show_mail])] for event in MAIL_EVENTS}


def _sdk_server(server: McpServer) -> dict[str, Any]:
    """Claude Code fills in ${VARIABLES} itself, so a secret never shows on its command line."""
    if server.url is not None:
        return {"type": "http", "url": server.url, "headers": server.headers}
    installed = server.uvx_options and "VD_AGENT" in os.environ  # an agent's image already holds its packages
    env = {"UV_OFFLINE": "1"} if installed else {}
    return {"type": "stdio", "command": server.command, "args": server.args, "env": env | server.env}


def _skill_names(folder: Path) -> list[str]:
    """Claude Code loads the folder as a plugin, so it calls each skill <folder>:<skill>."""
    return [f"{folder.name}:{skill.name}" for skill in sorted((folder / "skills").iterdir())]


class ClaudeHarness:
    async def run(self, request: HarnessRequest) -> HarnessResult:
        header = request.agent.header
        server = create_sdk_mcp_server(SERVER, tools=[_sdk_tool(t) for t in request.tools])
        options = ClaudeAgentOptions(
            system_prompt=request.system_prompt,
            model=header.model,
            effort=header.effort,
            cwd=str(request.cwd),
            mcp_servers={SERVER: server, **{name: _sdk_server(s) for name, s in header.mcp_servers.items()}},
            allowed_tools=allowed_tools(request),
            skills=_skill_names(request.skills) if request.skills else [],  # never a repo's own
            permission_mode="dontAsk",
            max_budget_usd=request.max_budget_usd,
            max_buffer_size=MOST_BYTES,
            session_store=request.session,
            session_store_flush="eager",  # the default saves only when the run ends, so a crash would lose all of it (R35)
            resume=request.session_id if request.resume else None,
            session_id=None if request.resume else request.session_id,
            setting_sources=["project"],  # each repo's CLAUDE.md or AGENTS.md, once the agent opens a file there (R55)
            env=request.env,
            hooks=_mail_hooks(request),
            plugins=[{"type": "local", "path": str(request.skills)}] if request.skills else [],
        )
        cost_before = await request.session.cost_usd() if request.resume and request.session else 0.0
        ended = await _until_the_end(request.prompt, options, request.timeout_s)
        result = ended.result
        if result is None:
            return HarnessResult(text="", is_error=True, error=ended.error, timed_out=ended.timed_out)
        # Claude Code reports the total of the whole session, earlier runs included.
        cost = None if result.total_cost_usd is None else result.total_cost_usd - cost_before
        if result.is_error:
            detail = "; ".join(result.errors or []) or (result.result if ended.limit else None) or result.subtype
            return HarnessResult(text=result.result or "", cost_usd=cost, is_error=True, error=detail, limit=ended.limit)
        return HarnessResult(text=result.result or "", cost_usd=cost)

    async def ask(self, question: Question) -> Answer:
        options = ClaudeAgentOptions(
            system_prompt=question.system_prompt,
            model=question.model,
            effort=question.effort,
            cwd=str(question.cwd),
            tools=READ_ONLY_TOOLS if question.can_read else [],
            permission_mode="dontAsk",
            max_budget_usd=question.max_budget_usd,
            max_buffer_size=MOST_BYTES,
            setting_sources=[],
            verbatim_prompts=True,
            output_format={"type": "json_schema", "schema": question.answer_schema},
            env=NO_GITHUB_TOKEN,
        )
        ended = await _until_the_end(question.prompt, options, question.timeout_s)
        result = ended.result
        if result is None:
            return Answer(None, None, ended.error, came=False)
        cost = result.total_cost_usd or 0.0
        if result.is_error or result.structured_output is None:
            why = "; ".join(result.errors or []) or f"no answer ({result.subtype})"
            is_down = (
                result.is_error and result.subtype == "success"
            )  # an error of the API. Claude's own ends have a name, such as its budget
            return Answer(None, cost, why, ended.limit, came=not is_down)
        return Answer(result.structured_output, cost)


@dataclass
class _Ended:
    """How Claude Code ended: with a result, which can be an error too, or without one."""

    result: ResultMessage | None
    error: str = ""  # why there is no result
    timed_out: bool = False
    limit: PlanLimit | None = None


async def _until_the_end(prompt: str, options: ClaudeAgentOptions, timeout_s: float) -> _Ended:
    result: ResultMessage | None = None
    limit: PlanLimit | None = None
    error = "the agent ended without a result"
    try:
        async with asyncio.timeout(timeout_s):
            async for message in query(prompt=prompt, options=options):
                if isinstance(message, ResultMessage):
                    result = message
                elif isinstance(message, RateLimitEvent):
                    info = message.rate_limit_info
                    limit = PlanLimit(info.resets_at) if info.status == "rejected" else None
                elif isinstance(message, MirrorErrorMessage) and isinstance(options.session_store, AgentSession):
                    agent_id = options.session_store.lock.agent_id
                    log.warning("%s: part of its session was not saved, and is missing if it resumes: %s", agent_id, message.error)
    except TimeoutError:
        return _Ended(None, f"timed out after {timeout_s:.0f}s", timed_out=True)
    except ClaudeSDKError as e:
        if not (result and result.is_error):
            result, error = None, f"{type(e).__name__}: {e}"
    # Extra usage lets a run go on past the limit. Then it ends well, or on something else, such as its budget.
    is_limited = limit is not None and result is not None and result.is_error and result.subtype == "success"
    return _Ended(result, "" if result else error, limit=limit if is_limited else None)

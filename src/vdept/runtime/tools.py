"""Built-in tools every agent gets (R29), and the manager's built-in powers (R22).

Every agent: list_agents, describe_agent, send_message, message_human.
Workers: finish_task.
Managers: check_agents, assign_task, delegate_scope, update_plan, check_criteria, merge, finish, and with a reviewer
in the department (R40) open_pull_request and close_finding.
"""

from __future__ import annotations

import time
from dataclasses import replace

from ..department.routing import HUMAN, can_message
from ..git import run
from ..harness.base import ToolError, ToolSpec, schema
from ..messages.envelope import new_id
from ..messages.naming import token
from ..records.base import PERSON, Agent, LockLost, Message, Task, TooManyOpen
from .criteria import check_criteria
from .mail import next_message
from .plan import plan_file
from .pull_request_tools import close_finding, merge_reviewed, open_pull_request
from .shared import Outcome, Turn, log
from .team import describe


async def _start(turn: Turn, agent: Agent, task: Task, limit: int | None = None) -> None:
    """Save the task, then send it. If sending fails, the task goes out later."""
    try:
        await turn.rt.records.start(turn.lock, agent, task, limit)
    except TooManyOpen as e:
        raise ToolError(
            f"{limit} of your agents have not reported back yet (limits.max_reports); wait for one, or add to one of them"
        ) from e
    except LockLost as e:
        raise ToolError("another copy has taken over your work, so nothing was started. End your turn now.") from e
    try:
        await turn.rt.send_task(task)
    except Exception:
        log.exception("could not send %s; trying again later", task.id)


async def _send(turn: Turn, to: str, text: str, expects_reply: bool = False) -> None:
    """Save the message, then send it. If sending fails, the message goes out later."""
    message = Message(turn.me.request_id, turn.me.id, to, text, expects_reply)
    try:
        await turn.rt.records.add_message(turn.lock, message)
    except LockLost as e:
        raise ToolError("another copy has taken over your work, so nothing was sent. End your turn now.") from e
    try:
        await turn.rt.send_message(message)
    except Exception:
        log.exception("could not send %s; trying again later", message.id)


# --- every agent -------------------------------------------------------------------------


def _list_agents(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        reg = turn.rt.registry
        return "\n".join(f"{a.name} ({a.kind}): {a.purpose}" for a in reg.agents.values())

    return ToolSpec("list_agents", "List every agent in the department with what it is for.", schema({}), handler)


def _describe_agent(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        entry = turn.rt.registry.describe(args["name"])
        if entry is None:
            raise ToolError(f"no agent named {args['name']!r}")
        allowed = can_message(turn.rt.registry, turn.agent.name, entry.name)
        return (
            f"{entry.name} ({entry.kind})\nPurpose: {entry.purpose}\nAccepts: {entry.accepts}\nModel: {entry.model}\n"
            f"You may message it: {'yes' if allowed else 'no'}"
        )

    return ToolSpec(
        "describe_agent",
        "Describe one agent: what it is for, what it accepts, and whether you may message it.",
        schema({"name": {"type": "string"}}),
        handler,
    )


async def _wait_for_reply(turn: Turn, minutes: float) -> str:
    """A worker waits on its own mailbox for the answer (managers get answers as new turns)."""
    deadline = time.monotonic() + minutes * 60
    async with turn.reading_mail:
        while (left := deadline - time.monotonic()) > 0:
            message = await next_message(turn, timeout=min(5.0, max(left, 0.1)))
            if message is not None:
                return message
    return f"No reply within {minutes:g} minutes. Carry on, or finish as blocked."


def _send_message(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, me, to, text = turn.rt, turn.me, args["to"].strip(), args["text"]
        wait = float(args.get("wait_minutes") or 0)
        if turn.agent.is_manager:
            wait = 0  # a manager's replies arrive as new messages
        if to == HUMAN:
            return await _ask_human(turn, text, expects_reply=wait > 0, wait=wait)
        target = None if to in rt.registry.agents else await rt.records.get_agent(to)
        role = target.role if target else to
        if role not in rt.registry.agents:
            raise ToolError(f"there is no agent {to!r}; copy the id exactly as you were given it, or name a role")
        if not can_message(rt.registry, turn.agent.name, role):
            raise ToolError(f"you may not message {role} (relationships in project.yaml)")
        sent = f"Sent to {to}. The reply comes back to you."
        if target is None:
            if rt.registry.is_manager(role):
                raise ToolError("a manager is reached by its agent id, not by its role; use the id you were given")
            if rt.reviewer and role == rt.reviewer.name:
                raise ToolError("the reviewer only reviews pull requests")
            agent = replace(me, id=new_id(role), role=role, manager_id=me.id, name="question")
            await _start(turn, agent, Task(agent.id, text, {"kind": "question"}))  # a new agent, so it never waits for another task
        else:
            if rt.registry.is_manager(role) and target.status == "done":
                raise ToolError(f"{to} is already finished and reads no more messages")
            await _send(turn, target.id, text)
            if not rt.registry.is_manager(role) and target.machine is None:
                sent += " It is not working now: the message waits for its next task."
        return await _wait_for_reply(turn, wait) if wait > 0 else sent

    return ToolSpec(
        "send_message",
        "Send a message to an agent at work (by its agent id), to a role (a new agent answers), or to 'human'. "
        "Workers may wait up to wait_minutes for the reply.",
        schema(
            {
                "to": {"type": "string"},
                "text": {"type": "string"},
                "wait_minutes": {"type": "number", "minimum": 0, "maximum": 60},
            },
            required=["to", "text"],
        ),
        handler,
    )


async def _ask_human(turn: Turn, text: str, expects_reply: bool, wait: float = 0) -> str:
    rt = turn.rt
    if not can_message(rt.registry, turn.agent.name, HUMAN):
        raise ToolError("you may not message people (relationships in project.yaml)")
    await _send(turn, PERSON, text, expects_reply)
    if wait > 0:
        return await _wait_for_reply(turn, wait)
    if not expects_reply:
        return "Sent to the person."
    if turn.agent.is_manager:
        return "Sent to the person. Their answer arrives as a new message."
    return (
        "Sent to the person. Their answer is shown to you if it comes while you work. If you cannot go on without it, wait for it "
        "with send_message to 'human' and wait_minutes, or finish as blocked."
    )


def _message_human(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        return await _ask_human(turn, args["text"], bool(args.get("expects_reply")))

    return ToolSpec(
        "message_human",
        "Send an update or a question to the person who made the request, through their channel.",
        schema({"text": {"type": "string"}, "expects_reply": {"type": "boolean"}}, required=["text"]),
        handler,
    )


# --- workers -----------------------------------------------------------------------------


def _finish_task(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        turn.outcome = Outcome(args["status"], args["summary"])
        return "Recorded. End your turn now."

    return ToolSpec(
        "finish_task",
        "Report the task as done (with a summary) or blocked (with the question). Call once, at the end.",
        schema({"status": {"type": "string", "enum": ["done", "blocked"]}, "summary": {"type": "string"}}),
        handler,
    )


# --- managers ----------------------------------------------------------------------------


async def _agent_to_continue(turn: Turn, role: str, agent_id: str) -> Agent:
    started = {member.agent.id: member.agent for member in await turn.rt.records.team(turn.me.id) if member.agent.role == role}
    if agent_id not in started:
        raise ToolError(
            f"{agent_id!r} is not a {role} you started; yours: {', '.join(started) or 'none'}. Leave agent out to start a new one"
        )
    return started[agent_id]


async def _levels_above(turn: Turn) -> int:
    levels, manager_id = 0, turn.me.manager_id
    while manager_id:
        levels, manager_id = levels + 1, (await turn.rt.records.get_agent(manager_id)).manager_id
    return levels


def _check_agents(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        team = await turn.rt.records.team(turn.me.id)
        return "\n".join(describe(member, with_result=True) for member in team) or "You have not started any agents."

    return ToolSpec(
        "check_agents",
        "See how the agents you started are doing right now: who is working and for how long, who is waiting or has no machine, "
        "what each one last reported and what it has cost. You do not need it to wait: every report comes as a message of its own.",
        schema({}),
        handler,
    )


def _assign_task(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, me = turn.rt, turn.me
        role = args["role"]
        if role not in rt.registry.agents:
            raise ToolError(f"no agent named {role!r}; deployed agents: {', '.join(rt.registry.agents)}")
        if rt.registry.is_manager(role):
            raise ToolError("use delegate_scope to hand a scope to a manager")
        if rt.reviewer and role == rt.reviewer.name:
            raise ToolError("the reviewer reviews pull requests; use open_pull_request")
        if not can_message(rt.registry, turn.agent.name, role):
            raise ToolError(f"you may not assign work to {role} (relationships in project.yaml)")
        repos = list(args.get("repos") or [])
        unknown = [r for r in repos if rt.project.repo(r) is None]
        if unknown:
            raise ToolError(f"unknown repos {unknown}; project repos: {', '.join(r.name for r in rt.project.repos)}")
        if args.get("agent"):
            agent = await _agent_to_continue(turn, role, args["agent"].strip())
        else:
            name = (args.get("name") or "")[:40]
            agent = replace(me, id=new_id(role), role=role, manager_id=me.id, name=name)
        task = Task(agent.id, args["task"], {"criteria": args.get("criteria") or [], "repos": repos})
        await _start(turn, agent, task, rt.registry.limits.max_reports)
        return (
            f"Assigned {task.id} on branch {me.branch}. The result comes back as a new message. The agent id is {agent.id}: use it "
            "with send_message to correct the task while it runs, and as agent in assign_task to give the same worker more work later."
        )

    return ToolSpec(
        "assign_task",
        "Assign a task to a worker role, naming the repos it needs. It starts a new agent with no memory of earlier work, and new "
        "agents run in parallel. Give it a short name (for example 'checkout'); the answer has its agent id. For follow-up work that "
        "needs what an earlier worker knows, pass its id as agent: it keeps its memory, and its tasks run one after another.",
        schema(
            {
                "role": {"type": "string"},
                "task": {"type": "string"},
                "repos": {"type": "array", "items": {"type": "string"}},
                "name": {"type": "string"},
                "agent": {"type": "string"},
                "criteria": {"type": "array", "items": {"type": "string"}},
            },
            required=["role", "task"],
        ),
        handler,
    )


def _delegate_scope(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, me = turn.rt, turn.me
        managers = rt.registry.managers()
        role = args.get("manager") or turn.agent.name
        if role not in managers:
            raise ToolError(f"{role!r} is not a manager role; managers: {', '.join(managers)}")
        levels = await _levels_above(turn) + 2
        if levels > rt.registry.limits.max_depth:
            raise ToolError(f"that would be {levels} levels of managers; the limit is {rt.registry.limits.max_depth}")
        name, agent_id = token(args["name"][:40]).lower(), new_id(role)
        agent = Agent(
            id=agent_id,
            request_id=me.request_id,
            role=role,
            branch=f"{token(me.request_id)}/{name}-{agent_id.rsplit('-', 1)[1]}",
            base_branch=None if args.get("own_pull_request") else me.branch,
            manager_id=me.id,
            name=name,
        )
        task = Task(agent.id, args["task"], {"criteria": args.get("criteria") or []})
        await _start(turn, agent, task, rt.registry.limits.max_reports)
        return (
            f"Delegated scope {name!r}. Its manager's agent id is {agent.id}: use send_message to add to it. "
            f"Its team branch is {agent.branch}."
        )

    return ToolSpec(
        "delegate_scope",
        "Hand a sub-scope, with a short name (for example 'payments'), to a copy of a manager role, which owns it, plans it and "
        "reports back. Each call starts a new scope. Its work merges into your team branch, or with own_pull_request straight into "
        "main, for a piece that can ship alone.",
        schema(
            {
                "name": {"type": "string"},
                "task": {"type": "string"},
                "criteria": {"type": "array", "items": {"type": "string"}},
                "manager": {"type": "string"},
                "own_pull_request": {"type": "boolean"},
            },
            required=["name", "task"],
        ),
        handler,
    )


def _update_plan(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        path = plan_file(turn)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(args["markdown"].rstrip() + "\n")
        return f"Plan saved to {path.relative_to(turn.context.path)}; it is committed and pushed at the end of this turn."

    return ToolSpec(
        "update_plan",
        "Replace your plan file with this markdown. Keep the '## Success criteria' checklist in it.",
        schema({"markdown": {"type": "string"}}),
        handler,
    )


def _check_criteria(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        ok, report = await check_criteria(turn)
        return ("All criteria met.\n" if ok else "Not all criteria are met.\n") + report

    return ToolSpec(
        "check_criteria",
        "Run every success criterion in your plan against the team branch and report pass or fail for each.",
        schema({}),
        handler,
    )


def _merge(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, me = turn.rt, turn.me
        name = args["repo"]
        git = turn.repos.get(name)
        if git is None:
            raise ToolError(f"repo {name!r} is not in this workspace")
        ok, report = await check_criteria(turn)
        if not ok:
            raise ToolError("criteria are not met, so nothing was merged:\n" + report)
        base = me.base_branch or rt.project.repo(name).branch
        branch = me.branch
        if rt.reviewed_github_name(name) and not me.base_branch:
            return await merge_reviewed(turn, name, git)
        if not await git.remote_branch_exists(branch):
            raise ToolError(f"team branch {branch} does not exist on the remote")
        await git("checkout", "-q", "-B", base, f"origin/{base}")
        merged = await git("merge", "--no-ff", "-m", f"Merge {branch} ({me.id})", f"origin/{branch}", check=False)
        if not merged.ok:
            await git("merge", "--abort", check=False)
            raise ToolError(
                f"{branch} does not merge cleanly into {base}; rebase it onto the base first, or ask whoever changed it to:\n{merged.tail}"
            )
        pushed = await git("push", "-q", "origin", base, check=False)
        if pushed.ok:
            return f"Merged {branch} into {base} and pushed."
        # A protected base branch: merge through a pull request instead.
        pr = await run(["gh", "pr", "create", "--base", base, "--head", branch, "--fill"], git.path)
        merge = await run(["gh", "pr", "merge", branch, "--merge"], git.path)
        if merge.ok:
            return f"Merged {branch} into {base} through a pull request."
        raise ToolError(f"Direct push was rejected and the pull request merge failed:\n{pr.tail}\n{merge.tail}")

    return ToolSpec(
        "merge",
        "Merge your team branch into its base in one repo, once check_criteria passes. Into the main branch of a repo "
        "the reviewer covers, it merges your pull request once the review, the approvals and the checks are clear.",
        schema({"repo": {"type": "string"}}),
        handler,
    )


def _finish(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        status = args["status"]
        if status == "done":
            ok, report = await check_criteria(turn)
            if not ok:
                raise ToolError("You cannot finish as done until the success criteria are met:\n" + report)
        turn.outcome = Outcome(status, args["summary"])
        if status == "done":
            turn.closed = True
            return "Reported done to your parent; this scope is closed."
        return "Reported blocked to your parent; the scope stays open for the answer."

    return ToolSpec(
        "finish",
        "Report your scope to whoever gave it to you: done (only when the criteria pass; closes the scope) "
        "or blocked (with the question; the scope stays open).",
        schema({"status": {"type": "string", "enum": ["done", "blocked"]}, "summary": {"type": "string"}}),
        handler,
    )


def worker_tools(turn: Turn) -> list[ToolSpec]:
    return [_list_agents(turn), _describe_agent(turn), _send_message(turn), _message_human(turn), _finish_task(turn)]


def manager_tools(turn: Turn) -> list[ToolSpec]:
    for_review = [open_pull_request(turn), close_finding(turn)] if turn.rt.reviewer else []
    return [
        *for_review,
        _list_agents(turn),
        _describe_agent(turn),
        _send_message(turn),
        _message_human(turn),
        _check_agents(turn),
        _assign_task(turn),
        _delegate_scope(turn),
        _update_plan(turn),
        _check_criteria(turn),
        _merge(turn),
        _finish(turn),
    ]

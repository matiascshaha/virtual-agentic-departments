"""Built-in tools every agent gets (R29), and the manager's built-in powers (R22).

Every agent: list_agents, describe_agent, send_message, message_human.
Workers: finish_task.
Managers: assign_task, delegate_scope, update_plan, check_criteria, merge, finish.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..department.routing import HUMAN, can_message
from ..git import Git, run, sync_team_branch
from ..harness.base import ToolError, ToolSpec, schema
from ..messages.envelope import Envelope, new_id
from ..messages.naming import JobKey, token
from .plan import Criterion, branch_name, parse_criteria, plan_path
from .shared import Outcome, Turn

OUTPUT_TAIL = 3000


def _tail(text: str) -> str:
    text = text.strip()
    return text if len(text) <= OUTPUT_TAIL else "..." + text[-OUTPUT_TAIL:]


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
    rt = turn.rt
    subject, durable = rt.names.mailbox(turn.job), rt.names.mailbox_consumer(turn.job)
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        delivery = await rt.backend.bus.pull(subject, durable, timeout=min(5.0, max(deadline - time.monotonic(), 0.1)))
        if delivery is None:
            continue
        await delivery.ack()
        reply = Envelope.from_bytes(delivery.data)
        text = reply.payload.get("summary") or reply.payload.get("text") or ""
        return f"Reply from {reply.from_} ({reply.type}):\n{text}"
    return f"No reply within {minutes:g} minutes. Carry on, or finish as blocked."


def _send_message(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, to, text = turn.rt, args["to"].strip(), args["text"]
        wait = float(args.get("wait_minutes") or 0)
        if turn.agent.is_manager:
            wait = 0  # a manager's replies arrive as new messages
        if to == HUMAN:
            return await _ask_human(turn, text, expects_reply=wait > 0, wait=wait)
        env_common = dict(
            request_id=turn.env.request_id,
            task_id=new_id("msg"),
            from_=turn.agent.name,
            reply_to=turn.address,
            scope=turn.job.scope,
            branch=turn.env.branch,
            depth=turn.env.depth,
        )
        if "/" in to:  # a job address: request/scope/agent
            try:
                target = JobKey.parse(to)
            except ValueError as e:
                raise ToolError(f"{to!r} is not a job address (request/scope/agent)") from e
            if not can_message(rt.registry, turn.agent.name, target.role):
                raise ToolError(f"you may not message {target.role} (relationships in project.yaml)")
            await rt.send_to_job(
                to, Envelope(type="task.assigned", to=target.role, payload={"input": text, "kind": "message"}, **env_common)
            )
        else:
            if to not in rt.registry.agents:
                raise ToolError(f"no agent named {to!r}")
            if not can_message(rt.registry, turn.agent.name, to):
                raise ToolError(f"you may not message {to} (relationships in project.yaml)")
            if rt.registry.is_manager(to):
                raise ToolError("managers are addressed by job (request/scope/agent); use the job address you were given")
            env = Envelope(type="task.assigned", to=to, payload={"input": text, "kind": "message"}, **env_common)
            await rt.send(rt.names.tasks(to), env)
        if wait > 0:
            return await _wait_for_reply(turn, wait)
        return f"Sent to {to}. The reply comes back to {turn.address}."

    return ToolSpec(
        "send_message",
        "Send a message to another agent (by name), to a specific job (request/scope/agent), or to 'human'. "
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
    env = Envelope(
        type="human.question",
        request_id=turn.env.request_id,
        from_=turn.agent.name,
        to=HUMAN,
        reply_to=turn.address,
        scope=turn.job.scope,
        payload={"text": text, "expects_reply": expects_reply},
    )
    await rt.send(rt.names.humans_outbox, env)
    if wait > 0:
        return await _wait_for_reply(turn, wait)
    return "Sent to the person." + (" Their answer arrives as a new message." if expects_reply else "")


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


async def _add_report(turn: Turn, label: str) -> None:
    record = turn.record
    assert record is not None
    if label in record.reports:
        return
    limit = turn.rt.registry.limits.max_reports
    if len(record.reports) >= limit:
        raise ToolError(f"this scope already has {limit} direct reports (limits.max_reports); reuse one or delegate a sub-scope")
    record.reports.append(label)
    await turn.rt.put_record(record)


def _assign_task(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, record = turn.rt, turn.record
        role = args["role"]
        if role not in rt.registry.agents:
            raise ToolError(f"no agent named {role!r}; deployed agents: {', '.join(rt.registry.agents)}")
        if rt.registry.is_manager(role):
            raise ToolError("use delegate_scope to hand a scope to a manager")
        if not can_message(rt.registry, turn.agent.name, role):
            raise ToolError(f"you may not assign work to {role} (relationships in project.yaml)")
        repos = list(args.get("repos") or [])
        unknown = [r for r in repos if rt.project.repo(r) is None]
        if unknown:
            raise ToolError(f"unknown repos {unknown}; project repos: {', '.join(r.name for r in rt.project.repos)}")
        worker = token(args.get("worker") or "") if args.get("worker") else ""
        agent = f"{role}.{worker}" if worker else role
        await _add_report(turn, agent)
        task_id = new_id("task")
        env = Envelope(
            type="task.assigned",
            request_id=turn.job.request_id,
            task_id=task_id,
            from_=turn.agent.name,
            to=role,
            reply_to=turn.address,
            scope=turn.job.scope,
            branch=record.branch,
            depth=record.depth,
            payload={
                "input": args["task"],
                "kind": "task",
                "worker": worker,
                "criteria": args.get("criteria") or [],
                "repos": repos,
                "base_branch": record.base_branch,
            },
        )
        await rt.send(rt.names.tasks(role), env)
        return f"Assigned {task_id} to {agent} on branch {record.branch}. The result comes back as a new message."

    return ToolSpec(
        "assign_task",
        "Assign a task to a worker role, naming the repos it needs. Give a worker label (for example 'checkout') to run "
        "several copies of a role on separate pieces; the same label keeps the same session.",
        schema(
            {
                "role": {"type": "string"},
                "task": {"type": "string"},
                "repos": {"type": "array", "items": {"type": "string"}},
                "worker": {"type": "string"},
                "criteria": {"type": "array", "items": {"type": "string"}},
            },
            required=["role", "task"],
        ),
        handler,
    )


def _delegate_scope(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, record = turn.rt, turn.record
        managers = rt.registry.managers()
        role = args.get("manager") or turn.agent.name
        if role not in managers:
            raise ToolError(f"{role!r} is not a manager role; managers: {', '.join(managers)}")
        depth = record.depth + 1
        if depth >= rt.registry.limits.max_depth:
            raise ToolError(f"that would be {depth + 1} levels of managers; the limit is {rt.registry.limits.max_depth}")
        scope = token(args["scope"]).lower()
        child = JobKey(turn.job.request_id, scope, role)
        if child == turn.job:
            raise ToolError("a sub-scope needs a different name from your own scope")
        await _add_report(turn, f"{role}:{scope}")
        env = Envelope(
            type="task.assigned",
            request_id=turn.job.request_id,
            task_id=new_id("scope"),
            from_=turn.agent.name,
            to=role,
            reply_to=turn.address,
            scope=scope,
            branch=branch_name(child),
            depth=depth,
            payload={
                "input": args["task"],
                "kind": "scope",
                "criteria": args.get("criteria") or [],
                "base_branch": record.branch,
            },
        )
        await rt.send(rt.names.tasks(role), env)
        return f"Delegated scope {scope!r}. Its manager's job address is {child}; its team branch is {branch_name(child)}."

    return ToolSpec(
        "delegate_scope",
        "Hand a sub-scope (for example 'payments') to a copy of a manager role, which owns it, plans it and reports back.",
        schema(
            {
                "scope": {"type": "string"},
                "task": {"type": "string"},
                "criteria": {"type": "array", "items": {"type": "string"}},
                "manager": {"type": "string"},
            },
            required=["scope", "task"],
        ),
        handler,
    )


def _plan_file(turn: Turn) -> Path:
    if turn.context is None:
        raise ToolError("this project has no context_repo in project.yaml, so there is nowhere to keep the plan")
    return plan_path(turn.context.path, turn.job)


def _update_plan(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        path = _plan_file(turn)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(args["markdown"].rstrip() + "\n")
        return f"Plan saved to {path.relative_to(turn.context.path)}; it is committed and pushed at the end of this turn."

    return ToolSpec(
        "update_plan",
        "Replace your plan file with this markdown. Keep the '## Success criteria' checklist in it.",
        schema({"markdown": {"type": "string"}}),
        handler,
    )


async def _prepare_repo(git: Git, branch: str, base: str, agent: str) -> str | None:
    """Push the agent's own work on the branch, then check out the branch as everyone pushed it."""
    note = await sync_team_branch(git, branch, base, f"{agent}: work before checking the criteria")
    if note:
        return note
    if not await git.remote_branch_exists(branch):
        return f"team branch {branch} does not exist on the remote yet: nobody has pushed work to it"
    return None


async def check_criteria(turn: Turn) -> tuple[bool, str]:
    path = _plan_file(turn)
    if not path.exists():
        return False, "No plan file yet."
    criteria = parse_criteria(path.read_text())
    if not criteria:
        return False, "The plan has no success criteria. Add a '## Success criteria' checklist."
    record = turn.record
    lines, all_ok = [], True
    prepared: dict[str, str | None] = {}
    for c in criteria:
        ok, detail = await _check_one(turn, c, record.branch if record else turn.env.branch or "", prepared)
        all_ok &= ok
        lines.append(f"[{'PASS' if ok else 'FAIL'}] {c.text}" + (f"\n{detail}" if detail else ""))
    return all_ok, "\n".join(lines)


async def _check_one(turn: Turn, c: Criterion, branch: str, prepared: dict[str, str | None]) -> tuple[bool, str]:
    if c.kind == "review":
        return c.checked, "" if c.checked else "not ticked yet: tick it in the plan once the review approves"
    repo_name = c.repo or next((n for n in turn.repos if n != turn.rt.project.context_repo), None)
    git = turn.repos.get(repo_name or "")
    if git is None:
        return False, f"repo {repo_name!r} is not in this workspace"
    if repo_name not in prepared:
        base = (turn.record.base_branch if turn.record else None) or turn.rt.project.repo(repo_name).branch
        prepared[repo_name] = await _prepare_repo(git, branch, base, turn.agent.name)
    if prepared[repo_name]:
        return False, prepared[repo_name]
    result = await run(c.command or "true", git.path, timeout=1800)
    return result.ok, _tail(result.output)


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
        rt, record = turn.rt, turn.record
        name = args["repo"]
        git = turn.repos.get(name)
        if git is None:
            raise ToolError(f"repo {name!r} is not in this workspace")
        ok, report = await check_criteria(turn)
        if not ok:
            raise ToolError("criteria are not met, so nothing was merged:\n" + report)
        base = record.base_branch or rt.project.repo(name).branch
        branch = record.branch
        if not await git.remote_branch_exists(branch):
            raise ToolError(f"team branch {branch} does not exist on the remote")
        await git("checkout", "-q", "-B", base, f"origin/{base}")
        merged = await git("merge", "--no-ff", "-m", f"Merge {branch} ({turn.address})", f"origin/{branch}", check=False)
        if not merged.ok:
            await git("merge", "--abort", check=False)
            raise ToolError(
                f"{branch} does not merge cleanly into {base}; rebase it onto the base first, or ask whoever changed it to:\n{_tail(merged.output)}"
            )
        pushed = await git("push", "-q", "origin", base, check=False)
        if pushed.ok:
            return f"Merged {branch} into {base} and pushed."
        # A protected base branch: merge through a pull request instead.
        pr = await run(["gh", "pr", "create", "--base", base, "--head", branch, "--fill"], git.path)
        merge = await run(["gh", "pr", "merge", branch, "--merge"], git.path)
        if merge.ok:
            return f"Merged {branch} into {base} through a pull request."
        raise ToolError(f"Direct push was rejected and the pull request merge failed:\n{_tail(pr.output)}\n{_tail(merge.output)}")

    return ToolSpec(
        "merge",
        "Merge your team branch into its base in one repo, once check_criteria passes. Only managers can merge.",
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
    return [
        _list_agents(turn),
        _describe_agent(turn),
        _send_message(turn),
        _message_human(turn),
        _assign_task(turn),
        _delegate_scope(turn),
        _update_plan(turn),
        _check_criteria(turn),
        _merge(turn),
        _finish(turn),
    ]

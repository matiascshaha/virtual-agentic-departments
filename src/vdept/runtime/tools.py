"""Built-in tools every agent gets (R29), and the manager's built-in powers (R22).

Every agent: list_agents, describe_agent, send_message, message_human.
Workers: finish_task.
Managers: assign_task, delegate_scope, update_plan, check_criteria, merge, finish, and with a reviewer
in the department (R40) open_pull_request and close_finding.
"""

from __future__ import annotations

import time

from ..department.routing import HUMAN, can_message
from ..git import run
from ..harness.base import ToolError, ToolSpec, schema
from ..messages.envelope import Envelope, new_id
from ..messages.naming import JobKey, token
from .criteria import check_criteria
from .mail import next_message
from .plan import branch_name, plan_file
from .pull_request_tools import close_finding, merge_reviewed, open_pull_request
from .shared import Outcome, Turn


def _unique(name: str) -> str:
    """The agent names the work so people can read it; the code makes the name unique (R46)."""
    return new_id(token(name[:40]).lower())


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


async def _is_job(turn: Turn, job: JobKey) -> bool:
    """Whether a manager started this job or a copy works on it, so a mistyped address is an error, not mail nobody reads."""
    rt, address = turn.rt, str(job)
    if turn.record and address in turn.record.reports:
        return True
    if await rt.backend.leases.holder(address) is not None:
        return True
    for manager in rt.registry.managers():
        record = await rt.get_record(str(JobKey(job.request_id, job.scope, manager)))
        if record and address in record.reports:
            return True
    return False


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
            job = await rt.get_record("/".join(token(part) for part in to.split("/", 2)))
            if job and job.status == "closed":
                raise ToolError(f"{to} is already finished and reads no more messages")
            if not job and not await _is_job(turn, target):
                raise ToolError(f"there is no job {to!r}; copy the address exactly as you were given it")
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
            payload = {"input": text, "kind": "message", "worker": _unique("question")}  # a new job, so it never waits for another
            env = Envelope(type="task.assigned", to=to, payload=payload, **env_common)
            await rt.send(rt.names.tasks(to), env)
        if wait > 0:
            return await _wait_for_reply(turn, wait)
        sent = f"Sent to {to}. The reply comes back to {turn.address}."
        if "/" in to and not rt.registry.is_manager(target.role) and await rt.backend.leases.holder(str(target)) is None:
            sent += " No copy is working on that job now: the message waits for the job's next task."
        return sent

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


async def _start_task(turn: Turn, job: JobKey, env: Envelope) -> None:
    """Send the task, then record it: a crash in between may start it twice, but never leaves a job that nobody works on."""
    rt, record = turn.rt, turn.record
    assert record is not None and env.task_id is not None
    limit = rt.registry.limits.max_reports
    if str(job) not in record.open_jobs and len(record.open_jobs) >= limit:
        raise ToolError(f"{limit} of your jobs have not reported back yet (limits.max_reports); wait for one, or add to one of them")
    await rt.send(rt.names.tasks(env.to), env)
    record.add_task(env.task_id, str(job))
    await rt.put_record(record)


def _job_to_continue(turn: Turn, role: str, address: str) -> JobKey:
    started = [job for job in turn.record.reports if JobKey.parse(job).role == role] if turn.record else []
    if address not in started:
        raise ToolError(
            f"{address!r} is not a {role} job you started; yours: {', '.join(started) or 'none'}. Leave job out to start a new one"
        )
    return JobKey.parse(address)


def _assign_task(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, record = turn.rt, turn.record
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
        if args.get("job"):
            job = _job_to_continue(turn, role, args["job"].strip())
        else:
            job = JobKey(turn.job.request_id, turn.job.scope, f"{role}.{_unique(args.get('name') or 'task')}")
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
                "worker": job.label,
                "criteria": args.get("criteria") or [],
                "repos": repos,
                "base_branch": record.base_branch,
            },
        )
        await _start_task(turn, job, env)
        return (
            f"Assigned {task_id} on branch {record.branch}. The result comes back as a new message. Its job address is {job}: use it "
            "with send_message to correct the task while it runs, and as job in assign_task to give the same worker more work later."
        )

    return ToolSpec(
        "assign_task",
        "Assign a task to a worker role, naming the repos it needs. It starts a new job with no memory of earlier ones, and new jobs "
        "run in parallel. Give it a short name (for example 'checkout'); the answer has its address. For follow-up work that needs "
        "what an earlier worker knows, pass that job's address as job: it keeps its memory, and its tasks run one after another.",
        schema(
            {
                "role": {"type": "string"},
                "task": {"type": "string"},
                "repos": {"type": "array", "items": {"type": "string"}},
                "name": {"type": "string"},
                "job": {"type": "string"},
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
        scope = _unique(args["name"])
        child = JobKey(turn.job.request_id, scope, role)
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
                "base_branch": None if args.get("own_pull_request") else record.branch,
            },
        )
        await _start_task(turn, child, env)
        return (
            f"Delegated scope {scope!r}. Its manager's job address is {child}: use send_message to add to it. "
            f"Its team branch is {branch_name(child)}."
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
        if rt.reviewed_github_name(name) and not record.base_branch:
            return await merge_reviewed(turn, name, git)
        if not await git.remote_branch_exists(branch):
            raise ToolError(f"team branch {branch} does not exist on the remote")
        await git("checkout", "-q", "-B", base, f"origin/{base}")
        merged = await git("merge", "--no-ff", "-m", f"Merge {branch} ({turn.address})", f"origin/{branch}", check=False)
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
        _assign_task(turn),
        _delegate_scope(turn),
        _update_plan(turn),
        _check_criteria(turn),
        _merge(turn),
        _finish(turn),
    ]

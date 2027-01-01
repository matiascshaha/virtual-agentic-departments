"""Built-in tools every agent gets (R29), and the manager's built-in powers (R22).

Every agent: list_agents, describe_agent, send_message, message_human.
Workers: answer_on_pull_request, finish_task.
Managers: check_agents, assign_task, delegate_scope, save_requirements, update_plan, mark_step, open_pull_request, answer_on_pull_request,
follow_pull_request, check_criteria, finish, and for a GitHub organization open_repo and create_repo.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import PurePosixPath

from ..department.routing import HUMAN, can_message
from ..git import GitError
from ..github import GitHubError, comment, reply_in_thread
from ..harness.base import ToolError, ToolSpec, schema
from ..messages.envelope import new_id
from ..messages.naming import token
from ..records.base import PERSON, Agent, File, FollowedPull, LockLost, Message, Pull, Task, TooManyOpen
from .criteria import check_criteria
from .followed_pulls import PULL_URL, CannotFollow, address
from .gate import ROUNDS, changed_repos, feedback, in_words, try_change
from .mail import next_message
from .pauses import was_paused_since
from .places import place_free_while_waiting
from .plan import DECISIONS, REQUIREMENTS, Pushed, plan_file, push_context, section, steps, with_status
from .pull_news import RepoGone, look, note_gone, repo_on_github, waits_for_answer, who_hears
from .pull_requests import hand_in, open_pulls
from .repos import create_repo, find, open_repo, refresh
from .shared import MOST_REPOS, Outcome, Turn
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
    await turn.rt.send_saved(task)


async def _send(
    turn: Turn, to: str, text: str, expects_reply: bool = False, options: Sequence[str] = (), files: Sequence[File] = ()
) -> Task | Message:
    """Save the message, then send it. If sending fails, the message goes out later. An agent that had finished gets it as a task."""
    message = Message(turn.me.request_id, turn.me.id, to, text, expects_reply, options=list(options), files=list(files), model=turn.model)
    try:
        saved = await turn.rt.records.add_message(message, turn.lock)
    except LockLost as e:
        raise ToolError("another copy has taken over your work, so nothing was sent. End your turn now.") from e
    await turn.rt.send_saved(saved)
    return saved


def _new_agent(turn: Turn, role: str, name: str) -> Agent:
    """With a branch of its own, so its work reaches main by itself (R51)."""
    agent_id = new_id(role)
    branch = f"{token(turn.me.request_id)}/{token(name or role).lower()}-{agent_id.rsplit('-', 1)[1]}"
    return Agent(agent_id, turn.me.request_id, role, branch, turn.me.id, name)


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
    started = time.monotonic()
    deadline = started + minutes * 60
    async with turn.reading_mail, place_free_while_waiting(turn.rt, turn.lock):
        while (left := deadline - time.monotonic()) > 0:
            message = await next_message(turn, timeout=min(5.0, max(left, 0.1)))
            if message is not None:
                return message
    if await was_paused_since(turn.rt, started):
        return (
            "No reply yet, because the usage limit of the Claude plan paused the agents. The answer still comes: go on with what does not "
            "need it, or ask again and wait. Do not finish as blocked because of this."
        )
    return f"No reply within {minutes:g} minutes. Carry on, or finish as blocked."


def _send_message(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt, to, text = turn.rt, args["to"].strip(), args["text"]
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
            agent = _new_agent(turn, role, "question")
            await _start(turn, agent, Task(agent.id, text, {"kind": "question"}))  # a new agent, so it never waits for another task
        else:
            saved = await _send(turn, target.id, text, expects_reply=True)
            if isinstance(saved, Task):
                sent = f"Sent to {to}. It had finished, and now goes on with this, with its memory. Its result comes back to you."
            elif not rt.registry.is_manager(role) and target.machine is None:
                sent += " It has not started yet, and reads this when it does."
        return await _wait_for_reply(turn, wait) if wait > 0 else sent

    return ToolSpec(
        "send_message",
        "Send a message to an agent by its agent id, to a role (a new agent answers), or to 'human'. An agent that has finished "
        "goes on with its memory, for a question or a change that needs what it knows. "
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


MOST_WORDS = 200  # in one message to the person, unless they need more
MOST_OPTIONS, LONGEST_OPTION = 5, 75  # what Slack fits on a row of buttons, and on one


def in_plain_words(turn: Turn, text: str) -> None:
    """Send a message to the person back once when it is long or holds our ids (R69). Once, because they can have asked for just that."""
    if turn.was_told_to_be_plain:
        return
    roles = "|".join(re.escape(token(role)) for role in turn.rt.registry.agents)
    ids = re.findall(rf"\b(?:req|task|msg|run|{roles})-[0-9a-f]{{10}}\b", re.sub(r"https?://\S+", "", text))
    problems = [f"It holds ids that mean nothing to them: {', '.join(dict.fromkeys(ids))}. Say what the work is instead."] if ids else []
    if (count := len(text.split())) > MOST_WORDS:
        problems.append(f"It has {count} words, and they read it in a chat. Say the answer first and leave out what they do not need.")
    if problems:
        turn.was_told_to_be_plain = True
        raise ToolError(
            "Not sent yet. " + " ".join(problems) + " Then call this again. If they asked for exactly this, call it again as it is."
        )


async def _ask_human(
    turn: Turn, text: str, expects_reply: bool, wait: float = 0, options: Sequence[str] = (), files: Sequence[File] = ()
) -> str:
    rt = turn.rt
    if not can_message(rt.registry, turn.agent.name, HUMAN):
        raise ToolError("you may not message people (relationships in project.yaml)")
    if not (expects_reply or files or turn.agent.is_manager or await _person_wrote_to(turn)):
        raise ToolError(
            "a worker writes to the person only to ask a question, to answer them, or to send them a file. Put this in your finish_task summary: your manager "
            "tells the person what they need to know. If it is a question, set expects_reply."
        )
    if not text.strip():
        raise ToolError("the text is empty: say in one sentence what this is")
    in_plain_words(turn, text)
    await _send(turn, PERSON, text, expects_reply, options, files)
    turn.wrote_to_person = True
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


async def _person_wrote_to(turn: Turn) -> bool:
    return any(m.sender == PERSON and m.recipient == turn.me.id for m in await turn.rt.records.messages([turn.me.request_id]))


MOST_FILES, MOST_MB = 5, 20  # with one message


def _to_send(turn: Turn, paths: Sequence[str]) -> list[File]:
    """The files at these paths, which have to be in the agent's own workspace."""
    if len(paths) > MOST_FILES:
        raise ToolError(f"give at most {MOST_FILES} files with one message")
    files, home = [], turn.workspace.resolve()
    for path in paths:
        file = (home / path).resolve()
        if not file.is_relative_to(home) or not file.is_file():
            raise ToolError(f"there is no file {path!r} in your workspace, {home}")
        if not 0 < file.stat().st_size <= MOST_MB * 1024 * 1024:
            raise ToolError(f"{path!r} is empty or over {MOST_MB} MB")
        files.append(File(path, file.name, file.read_bytes()))
    return files


def _message_human(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        options = [option.strip() for option in args.get("options") or [] if option.strip()]
        if len(options) > MOST_OPTIONS or any(len(option) > LONGEST_OPTION for option in options):
            raise ToolError(f"give at most {MOST_OPTIONS} options, each of at most {LONGEST_OPTION} characters")
        files = _to_send(turn, args.get("files") or [])
        return await _ask_human(turn, args["text"], bool(options or args.get("expects_reply")), options=options, files=files)

    return ToolSpec(
        "message_human",
        "Write to the person who made the request, through their channel: a question only they can settle (with expects_reply), an answer, "
        "a failure that stops the work, or something they have to do. Not for progress, which they can see. For a question with a few likely "
        f"answers, give those as options, the one you recommend first: they answer with one tap, or in words. At most {LONGEST_OPTION} characters each. files are paths of pictures, PDFs or other files in your workspace, which they get with the message: "
        f"at most {MOST_FILES}, of {MOST_MB} MB each. Make them outside repos/, unless they belong in one.",
        schema(
            {
                "text": {"type": "string"},
                "expects_reply": {"type": "boolean"},
                "options": {"type": "array", "items": {"type": "string"}},
                "files": {"type": "array", "items": {"type": "string"}},
            },
            required=["text"],
        ),
        handler,
    )


# --- workers -----------------------------------------------------------------------------


READ_YOUR_CHANGE = """Recorded. Before you end your turn, read your whole change once, the way its reviewer will:
{commands}
A change that is sent back costs minutes, and this costs seconds. Look for:

- A case of your piece in the plan, or a sentence of your task or its page, that no test would catch if it went wrong.
- A test that checks only a part of the result, such as the last line or the number of lines, where all of it can be compared.
- A line that breaks the repo's instructions or your code standard, such as a comment where they allow none. Open both again now.
  That the older code around it breaks a rule too does not excuse a new line.
- Input that is wrong in a way you did not think of, and is accepted or ends in a crash.
- Files, options and code that nobody asked for.

Fix what you find, run the tests again, and end your turn. Call finish_task again only if your summary changes."""


def _finish_task(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        turn.outcome = Outcome(args["status"], args["summary"], args.get("title") or "")
        repos = [] if turn.has_read_own_change or args["status"] != "done" else await changed_repos(turn)
        if not repos:
            return "Recorded. End your turn now."
        turn.has_read_own_change = True
        commands = [f"  cd {turn.repos[r].path} && git add -N . && git diff --merge-base origin/{turn.rt.repo(r).branch}" for r in repos]
        return READ_YOUR_CHANGE.format(commands="\n".join(commands))

    return ToolSpec(
        "finish_task",
        "Report the task as done (with a summary) or blocked (with the question). Call once, at the end. When you changed code, "
        "the summary also becomes the text of the pull request, and title its title: what changes, in under 70 characters.",
        schema(
            {
                "status": {"type": "string", "enum": ["done", "blocked"]},
                "summary": {"type": "string"},
                "title": {"type": "string"},
            },
            required=["status", "summary"],
        ),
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
        rt = turn.rt
        role = args["role"]
        if role not in rt.registry.agents:
            raise ToolError(f"no agent named {role!r}; deployed agents: {', '.join(rt.registry.agents)}")
        if rt.registry.is_manager(role):
            raise ToolError("use delegate_scope to hand a scope to a manager")
        if not can_message(rt.registry, turn.agent.name, role):
            raise ToolError(f"you may not assign work to {role} (relationships in project.yaml)")
        repos = list(args.get("repos") or [])
        unknown = [r for r in repos if await find(rt, r) is None]
        if unknown:
            raise ToolError(f"unknown repos {unknown}; project repos: {', '.join(list(rt.repos)[:MOST_REPOS])}")
        files = _files(turn, role, repos, args.get("files") or [])
        if args.get("agent"):
            agent = await _agent_to_continue(turn, role, args["agent"].strip())
        else:
            agent = _new_agent(turn, role, (args.get("name") or "")[:40])
        task = Task(agent.id, args["task"], {"criteria": args.get("criteria") or [], "repos": repos, "files": files})
        await _start(turn, agent, task, rt.registry.limits.max_reports)
        return (
            f"Assigned {task.id} on branch {agent.branch}. The result comes back as a new message. The agent id is {agent.id}: use it "
            "with send_message to correct the task while it runs, and as agent in assign_task to give the same worker more work later."
        )

    return ToolSpec(
        "assign_task",
        "Assign a task to a worker role, naming the repos it needs, and the files or folders it changes, such as backend/app/orders.py, without patterns. It waits "
        "while another worker is in one of them. Give an empty list when it changes nothing, or to try two approaches at once. It starts a new agent with no memory of earlier work, and new "
        "agents run in parallel. Give it a short name (for example 'checkout'); the answer has its agent id. For follow-up work that "
        "needs what an earlier worker knows, pass its id as agent: it keeps its memory, and its tasks run one after another.",
        schema(
            {
                "role": {"type": "string"},
                "task": {"type": "string"},
                "repos": {"type": "array", "items": {"type": "string"}},
                "files": {"type": "array", "items": {"type": "string"}},
                "name": {"type": "string"},
                "agent": {"type": "string"},
                "criteria": {"type": "array", "items": {"type": "string"}},
            },
            required=["role", "task", "files"],
        ),
        handler,
    )


def _files(turn: Turn, role: str, repos: list[str], paths: list[str]) -> list[str]:
    """Each path in one form: <repo>/<path in it>."""
    project, files = turn.rt.project, []
    known = [*repos, *turn.rt.agents[role].header.repos, *([project.shared_library] if project.shared_library else [])]
    for path in paths:
        if "*" in path:
            raise ToolError(f"{path!r} is a pattern. Name the folder instead, or each file")
        parts = PurePosixPath(path.strip().removeprefix("/").removeprefix("repos/")).parts
        if parts and len(set(known)) == 1 and parts[0] not in (known[0], "context"):
            parts = (known[0], *parts)  # there is only one repo that it can be in
        if not parts or parts[0] not in known or ".." in parts:
            raise ToolError(
                f"{path!r} is not in a repo of this task. Start each path with one of: {', '.join(known) or '(none, give repos)'}"
            )
        files.append("/".join(parts))
    return files


def _delegate_scope(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        rt = turn.rt
        managers = rt.registry.managers()
        role = args.get("manager") or turn.agent.name
        if role not in managers:
            raise ToolError(f"{role!r} is not a manager role; managers: {', '.join(managers)}")
        levels = await _levels_above(turn) + 2
        if levels > rt.registry.limits.max_depth:
            raise ToolError(f"that would be {levels} levels of managers; the limit is {rt.registry.limits.max_depth}")
        name = token(args["name"][:40]).lower()
        agent = _new_agent(turn, role, name)
        task = Task(agent.id, args["task"], {"criteria": args.get("criteria") or []})
        await _start(turn, agent, task, rt.registry.limits.max_reports)
        return (
            f"Delegated scope {name!r}. Its manager's agent id is {agent.id}: use send_message to add to it. "
            f"Its plan is in context/{agent.branch}/plan.md."
        )

    return ToolSpec(
        "delegate_scope",
        "Hand a sub-scope, with a short name (for example 'payments'), to a copy of a manager role, which owns it, plans it and "
        "reports back once all of it is on main. Each call starts a new scope.",
        schema(
            {
                "name": {"type": "string"},
                "task": {"type": "string"},
                "criteria": {"type": "array", "items": {"type": "string"}},
                "manager": {"type": "string"},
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
        saved = f"Plan saved to {path.relative_to(turn.context.path)}"
        pushed = await share_context(turn, f"{turn.me.label}: plan update")
        if pushed.problem:
            return (
                f"{saved}, but workers cannot read it yet, because the push failed: {pushed.problem}\n"
                "It is tried again at the end of this turn."
            )
        news = f" Sent what changed for them to {', '.join(pushed.told)}." if pushed.told else ""
        return f"{saved} and pushed: a worker that starts now reads it.{news}" + (f" {OVERTAKEN}" if pushed.overtaken else "")

    return ToolSpec(
        "update_plan",
        "Replace your plan file with this markdown. Keep the '## Conventions', the '## Test cases' and the '## Success criteria' "
        "checklist in it. A worker reads the plan when it starts, so save the pieces and the conventions before you assign the work. Workers "
        "at work get the conventions and the test cases as a message when these change, so do not send those yourself. "
        f"It also shares your changes to context/{DECISIONS}, so edit that first.",
        schema({"markdown": {"type": "string"}}),
        handler,
    )


def _mark_step(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        path, number, status = plan_file(turn), int(args["step"]), args["status"]
        if not path.is_file():
            raise ToolError("there is no plan yet: save one with update_plan first")
        path.write_text(with_status(path.read_text(), number, status))
        await _show_steps(turn)  # it is pushed at the end of the turn
        return f"Step {number} is {status}."

    return ToolSpec(
        "mark_step",
        "Change the status of one row under '## Steps' in your plan, by its place in the table. The person sees it at once.",
        schema({"step": {"type": "integer", "minimum": 1}, "status": {"type": "string", "enum": ["to do", "working", "done"]}}),
        handler,
    )


async def _show_steps(turn: Turn) -> None:
    """Keep the plan's steps where the channels can see them."""
    path = plan_file(turn)
    now = steps(path.read_text()) if path.is_file() else []
    if now != turn.me.steps:
        await turn.rt.records.save_steps(turn.lock, now)
        turn.me.steps = now


SHARED_IN_A_PLAN = {
    "conventions": "The conventions in the plan are now these. Change what you already wrote where it breaks one:",
    "test cases": "The test cases in the plan are now these. Those of your piece are yours to test:",
}


async def share_context(turn: Turn, message: str) -> Pushed:
    """Push the context repo, and tell the workers at work what changed for them in the plan. Every push does this, because a manager also
    edits the plan as a file and shares it with another tool, or by ending its turn."""
    path = plan_file(turn)
    await _show_steps(turn)
    main = turn.rt.repo(turn.rt.project.context_repo).branch
    before = await turn.context.file_at(f"origin/{main}", str(path.relative_to(turn.context.path)))
    pushed = await push_context(turn.rt, turn.context, message)
    if not pushed.problem and path.is_file():
        pushed.told = await _tell_what_changed(turn, before, path.read_text())
    return pushed


async def _tell_what_changed(turn: Turn, before: str, after: str) -> list[str]:
    """Send the workers at work what changed in the plan's conventions and test cases: they read the plan before that (R38, R59)."""
    now = {title: section(after, title) for title in SHARED_IN_A_PLAN}
    news = [f"{says}\n\n{now[title]}" for title, says in SHARED_IN_A_PLAN.items() if now[title] and now[title] != section(before, title)]
    if not news:
        return []
    team = await turn.rt.records.team(turn.me.id)
    at_work = [m.agent for m in team if m.is_open and m.agent.status == "working" and not turn.rt.registry.is_manager(m.agent.role)]
    for agent in at_work:
        await _send(turn, agent.id, "\n\n".join(news))
    return [agent.id for agent in at_work]


OVERTAKEN = (
    f"Another request changed context/{REQUIREMENTS} or context/{DECISIONS} at the same time. Where you both changed the same lines, "
    "theirs were kept. Read both again now: put back what is missing of yours, give a new row a free ID, and see whether theirs "
    "contradicts your request."
)


def _save_requirements(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        if turn.context is None:
            raise ToolError("this project has no context_repo in project.yaml, so there is nowhere to keep its requirements")
        if not (turn.context.path / REQUIREMENTS).is_file():
            raise ToolError(f"there is no context/{REQUIREMENTS} yet: write it first")
        pushed = await share_context(turn, f"{turn.me.label}: requirements")
        if pushed.problem:
            raise ToolError(f"the requirements could not be pushed, so other requests do not see them yet: {pushed.problem}")
        return OVERTAKEN if pushed.overtaken else "The requirements are shared: every request and every worker that starts now reads them."

    return ToolSpec(
        "save_requirements",
        f"Share your changes to context/{REQUIREMENTS}, the project's requirements, with every other request. Edit the file first, then call "
        "this at once.",
        schema({}),
        handler,
    )


def _check_criteria(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        ok, report = await check_criteria(turn)
        return ("All criteria met.\n" if ok else "Not all criteria are met.\n") + report

    return ToolSpec(
        "check_criteria",
        "Run every success criterion in your plan on the latest main, where the merged pieces are, and report pass or fail for each.",
        schema({}),
        handler,
    )


def _open_repo(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        name = args["repo"]
        try:
            await open_repo(turn, name)
        except (GitError, GitHubError) as e:
            raise ToolError(str(e)) from e
        return f"It is in repos/{name}, on your branch {turn.me.branch}."

    return ToolSpec(
        "open_repo",
        "Check out one of the organization's repos in repos/, on your branch, to read it, run its success criteria or make a small change. "
        "Workers get the repos of their task by themselves.",
        schema({"repo": {"type": "string"}}),
        handler,
    )


def _create_repo(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        name = args["name"].strip()
        try:
            await create_repo(turn.rt, name, args["description"])
        except (GitError, GitHubError) as e:
            raise ToolError(str(e)) from e
        return f"Created {name}, private, with only a README. Workers can use it now, and you can with open_repo."

    return ToolSpec(
        "create_repo",
        "Create a repo in the project's organization, when the planned work needs one that does not exist. You do not have to ask anyone. "
        "The name says what it is for, and the description, in one line, tells other agents when to use it. Only a person can delete, "
        "rename or archive one, so look in the list of repos first.",
        schema({"name": {"type": "string"}, "description": {"type": "string"}}, required=["name", "description"]),
        handler,
    )


def _open_pull_request(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        name, git = args["repo"], turn.repos.get(args["repo"])
        if git is None:
            raise ToolError(f"repo {name!r} is not in this workspace" + (": call open_repo first" if turn.rt.project.github_org else ""))
        try:
            if agent_id := (args.get("agent") or "").strip():
                return await _let_through(turn, agent_id, name, args["title"], args["summary"])
            return await _own_change(turn, name, args["title"], args["summary"])
        except (GitError, GitHubError) as e:
            raise ToolError(str(e)) from e
        except LockLost as e:
            raise ToolError("another copy has taken over your work. End your turn now.") from e

    return ToolSpec(
        "open_pull_request",
        "Hand in the change you made yourself on your branch in one repo. It first gets the repo's checks and a code review, like a "
        "worker's change, and you fix what they find. Workers' pull requests open by themselves. Only when a worker is blocked "
        "because its change did not pass, and you decide that it is good as it is, pass its id as agent.",
        schema(
            {"repo": {"type": "string"}, "title": {"type": "string"}, "summary": {"type": "string"}, "agent": {"type": "string"}},
            required=["repo", "title", "summary"],
        ),
        handler,
    )


async def _own_change(turn: Turn, repo: str, title: str, summary: str) -> str:
    git, main = turn.repos[repo], turn.rt.repo(repo).branch
    if not await git.has_changes() and (await git("diff", "--quiet", f"origin/{main}", "HEAD", check=False)).ok:
        raise ToolError(f"there is no change of yours in {repo}: your branch {turn.me.branch} is the same as {main}")
    for pull in await open_pulls(turn.rt, turn.me.request_id, turn.me.id):
        if pull.repo == repo and await waits_for_answer(turn.rt, turn.me, pull):
            who = "your manager" if turn.me.manager_id else "the person"
            raise ToolError(
                f"{pull.url} is stuck: {ROUNDS} fixes in a row did not get it through. Give the piece to a worker, or ask {who} and end your "
                "turn. You can hand in one more fix after each answer."
            )
    tries = turn.tries.setdefault(repo, [])
    if len(tries) >= ROUNDS:
        raise ToolError(f"your change did not pass in {ROUNDS} tries. Give it to a worker, or ask the person with message_human.")
    task = replace(await turn.rt.records.latest_task(turn.me.id), instructions=f"{title}\n\n{summary}", details={})
    tries.append(await try_change(turn, task, [repo], tries[-1].problems if tries else [], summary if tries else ""))
    if tries[-1].review and tries[-1].review.limit:
        tries.pop()
        raise ToolError(
            "The usage limit of the Claude plan is reached, so nobody can review your change now. It is not handed in yet: call "
            "open_pull_request again. This does not count as a try."
        )
    if tries[-1].is_unreviewed:
        raise ToolError(
            f"The code review could not run ({tries[-1].review.error}), and a change that nobody reviewed is not handed in. Call "
            f"open_pull_request again (this was try {len(tries)} of {ROUNDS}), or give the change to a worker."
        )
    if not tries[-1].passed:
        raise ToolError(feedback(tries[-1], len(tries), again="call open_pull_request again", then="give it to a worker or ask the person"))
    found = in_words(tries[-1], len(tries))
    del turn.tries[repo]
    note, _ = await hand_in(turn.rt, turn.lock, git, turn.me, repo, title, f"{summary}\n\n{found}")
    return f"{note}\n\n{found}"


async def _let_through(turn: Turn, agent_id: str, repo: str, title: str, summary: str) -> str:
    member = next((m for m in await turn.rt.records.team(turn.me.id) if m.agent.id == agent_id), None)
    if member is None:
        raise ToolError(f"{agent_id!r} is not an agent you started")
    if member.is_open:
        raise ToolError(f"{agent_id} is still at work; wait for its report")
    if not await turn.repos[repo].remote_branch_exists(member.agent.branch):
        raise ToolError(f"{agent_id} has no work in {repo}")
    description = f"{summary}\n\n{turn.me.label} decided to open this. What {agent_id} reported:\n\n{member.task.result}"
    note, _ = await hand_in(turn.rt, turn.lock, turn.repos[repo], member.agent, repo, title, description, has_passed=False)
    return note


def _answer_on_pull_request(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        url, thread, text = args["url"], (args.get("thread") or "").strip(), args["text"]
        pull = next((p for p in await turn.rt.records.pulls(turn.me.request_id) if p.url == url and p.agent_id == turn.me.id), None)
        if pull is None:
            raise ToolError(f"{url} is not a pull request of yours")
        if thread and not any(key.startswith(f"{thread}:") for key in pull.told):
            raise ToolError(f"{thread!r} is not a thread you were told about; copy its id exactly, or leave it out")
        try:
            if thread:
                await reply_in_thread(thread, text)
            else:
                await comment(repo_on_github(turn.rt, pull), pull.number, text)
        except (GitHubError, LookupError) as e:
            raise ToolError(str(e)) from e
        return "Answered."

    return ToolSpec(
        "answer_on_pull_request",
        "Answer a comment on your pull request, for example why you do not change something. Give the thread's id to answer in it.",
        schema({"url": {"type": "string"}, "text": {"type": "string"}, "thread": {"type": "string"}}, required=["url", "text"]),
        handler,
    )


def _follow_pull_request(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        records, found = turn.rt.records, PULL_URL.match(args["url"].strip())
        if found is None:
            raise ToolError("give the full link, such as https://github.com/acme/shop/pull/12")
        conversation = await records.conversation(turn.me.request_id) or ""
        if not conversation.startswith("slack:"):
            raise ToolError("the person did not write in Slack, and only there VD can tell them about a pull request")
        try:
            url = address(turn.rt.project, *found.groups())
        except CannotFollow as e:
            raise ToolError(str(e)) from e
        await records.follow_pull(FollowedPull(conversation, url, (await records.thread(turn.me.request_id) or {}).get("person")))
        return "VD tells the person from now on, in their thread. You have nothing left to do for it."

    return ToolSpec(
        "follow_pull_request",
        "When the person wants to hear how a pull request goes, have VD write in their thread when its checks finish, someone reviews it or it "
        "is merged. Not needed for your team's own.",
        schema({"url": {"type": "string"}}, required=["url"]),
        handler,
    )


async def _not_merged(turn: Turn) -> tuple[list[Pull], list[Pull]]:
    """The scope's pull requests that are still open, as GitHub has them now, and those that were closed without this manager hearing it."""
    team, waiting, closed = await turn.rt.records.team(turn.me.id), [], []
    hears_itself = {m.agent.id for m in team if who_hears(turn.rt, m.agent) != turn.me.id}  # managers, about their own pull requests
    try:
        await refresh(turn.rt)
    except GitError as e:
        raise ToolError(str(e)) from e
    for pull in await open_pulls(turn.rt, turn.me.request_id, turn.me.id, *(member.agent.id for member in team)):
        try:
            status = (await look(turn.rt, pull)).status
        except RepoGone:
            if pull.agent_id not in hears_itself:  # this manager knows now, so it is not told again
                await note_gone(turn.rt, pull)
            continue
        except (GitHubError, LookupError):
            status = "open"
        if status == "open":
            waiting.append(pull)
        elif pull.agent_id not in hears_itself:  # finish tells this manager now, so it is not told again
            await turn.rt.records.update_pull(replace(pull, status=status), pull.told)
            closed += [pull] if status == "closed" else []
    return waiting, closed


def _listed(pulls: list[Pull]) -> str:
    return "\n".join(f"- repos/{pull.repo}: {pull.url}" for pull in pulls)


async def _has_told_person(turn: Turn) -> bool:
    """Whether the last thing said between this manager and the person came from the manager."""
    said = [m for m in await turn.rt.records.messages([turn.me.request_id]) if {m.sender, m.recipient} == {PERSON, turn.me.id}]
    said = [m for m in said if m.sender != PERSON or m.can_answer]
    return bool(said) and said[-1].sender == turn.me.id


def _finish(turn: Turn) -> ToolSpec:
    async def handler(args: dict) -> str:
        status = args["status"]
        if turn.me.manager_id is None:
            in_plain_words(turn, args["summary"])
        if not args["summary"].strip() and (turn.me.manager_id or status == "blocked" or not await _has_told_person(turn)):
            raise ToolError("the summary is empty: say what whoever gave you the work has now, or what you need")
        if status == "done":
            waiting, closed = await _not_merged(turn)  # first, so the criteria run on a main that has every merge
            ok, report = await check_criteria(turn)
            problems = [] if ok else ["You cannot finish as done until the success criteria are met:\n" + report]
            if closed:
                problems.append(
                    "These pull requests were closed without being merged, so their work is not on main:\n" + _listed(closed) + "\n"
                    "Find out why, for example from their comments, and decide what to do about each piece. Call finish again if it is done "
                    "without them."
                )
            if waiting:
                problems.append(
                    "These pull requests are not merged yet:\n" + _listed(waiting) + "\n"
                    "End your turn: you hear when each one is merged, closed or stuck. If one is not needed any more, close it on GitHub."
                )
            if problems:
                raise ToolError("\n\n".join(problems))
        turn.outcome = Outcome(status, args["summary"].strip())
        if status == "done":
            turn.closed = True
            return "Reported done to your parent; this scope is closed."
        return "Reported blocked to your parent; the scope stays open for the answer."

    return ToolSpec(
        "finish",
        "Report your scope to whoever gave it to you: done (only when the criteria pass on main and no pull request is open; closes the scope) "
        "or blocked (with the question; the scope stays open). When that is a person, the summary is the message they get: the result first, in "
        "a few plain sentences.",
        schema({"status": {"type": "string", "enum": ["done", "blocked"]}, "summary": {"type": "string"}}),
        handler,
    )


def worker_tools(turn: Turn) -> list[ToolSpec]:
    return [
        _list_agents(turn),
        _describe_agent(turn),
        _send_message(turn),
        _message_human(turn),
        _answer_on_pull_request(turn),
        _finish_task(turn),
    ]


def manager_tools(turn: Turn) -> list[ToolSpec]:
    return [
        _list_agents(turn),
        _describe_agent(turn),
        _send_message(turn),
        _message_human(turn),
        _check_agents(turn),
        _assign_task(turn),
        _delegate_scope(turn),
        _save_requirements(turn),
        _update_plan(turn),
        _mark_step(turn),
        *([_open_repo(turn), _create_repo(turn)] if turn.rt.project.github_org else []),
        _open_pull_request(turn),
        _answer_on_pull_request(turn),
        _follow_pull_request(turn),
        _check_criteria(turn),
        _finish(turn),
    ]

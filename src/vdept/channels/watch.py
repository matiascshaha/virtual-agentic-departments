"""The live page (R36): the projects, each request with its agents, what every agent does now, its work as it happens, and how it
went. It reads only the records (R48), and changes nothing.

It answers on this machine only, because it shows what people asked for and has no sign-in. To open it from another
machine, pass it on over a private network and name the address with `vd watch --name`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from importlib import resources
from pathlib import PurePath
from typing import Any
from urllib.parse import parse_qs

from ..records.base import PERSON, Member, Message, Overview, Pull, Records, Run
from ..records.describe import first_line

log = logging.getLogger(__name__)

ENTRIES = 40  # how far back in a session to look for what the agent does now
LINES = 60  # of an agent's work, on the wall
LINE = 600  # characters
SECRET_FILES = (".env", ".pem", ".key")  # their name is shown, never what is in them
HEAD_SECONDS = 10
HOSTS = {"localhost", "127.0.0.1"}  # another name can mean that a website is trying to read the page through the browser
FILES = {"/": ("watch.html", "text/html"), "/watch.js": ("watch.js", "text/javascript")}
HEADERS = (
    "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n"
    "Content-Security-Policy: default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'\r\n"
)


async def serve(projects: Mapping[str, Records], port: int, names: Collection[str] = ()) -> asyncio.Server:
    """``projects``: the records of each project, by its name. ``names``: what else the page may be opened as, for a private network that passes it on."""

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_SECONDS)
            status, kind, body = await _respond(projects, head.decode("latin-1"), {*HOSTS, *names})
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: {kind}; charset=utf-8\r\nContent-Length: {len(body)}\r\n{HEADERS}\r\n".encode()
            )
            writer.write(body)
            await writer.drain()
        writer.close()

    return await asyncio.start_server(answer, "127.0.0.1", port)


async def _respond(projects: Mapping[str, Records], head: str, hosts: Collection[str]) -> tuple[str, str, bytes]:
    first, *lines = head.split("\r\n")
    method, _, target = first.partition(" ")
    path, _, query = target.partition(" ")[0].partition("?")
    host = next((line.partition(":")[2].strip() for line in lines if line.lower().startswith("host:")), "")
    if host.partition(":")[0] not in hosts:
        return "403 Forbidden", "text/plain", b"Open this page as localhost."
    if method != "GET" or path not in {*FILES, "/data", "/work"}:
        return "404 Not Found", "text/plain", b"Not found."
    if path in FILES:
        name, kind = FILES[path]
        return "200 OK", kind, _file(name)
    try:
        if path == "/work":
            wanted = parse_qs(query).get("agent", [])
            sessions = await asyncio.gather(*(records.last_entries(wanted, ENTRIES) for records in projects.values()))
            shown: Any = {agent_id: work(entries) for found in sessions for agent_id, entries in found.items()}
        else:
            looks = await asyncio.gather(*(look(records) for records in projects.values()))
            shown = {
                "version": _version(),
                "now": datetime.now(UTC).timestamp(),
                "projects": [{"name": n, "requests": r} for n, r in zip(projects, looks, strict=True)],
            }
        return "200 OK", "application/json", json.dumps(shown).encode()
    except Exception:  # the page says so and asks again; the database may come back
        log.exception("could not read the records")
        return "503 Service Unavailable", "text/plain", b"Cannot read the records."


def _file(name: str) -> bytes:
    return (resources.files("vdept") / "channels" / name).read_bytes()


def _version() -> str:
    """Changes with the page's files, so that a page that was open during an update loads itself again."""
    return hashlib.sha256(b"".join(_file(name) for name, _ in FILES.values())).hexdigest()[:12]


async def look(records: Records) -> list[dict[str, Any]]:
    overview = await records.overview()
    messages = await records.messages([request.id for request in overview.requests])
    at_work = [member.agent.id for member in overview.members if _live_run(member)]
    return describe(overview, messages, await records.last_entries(at_work, ENTRIES))


def describe(overview: Overview, messages: Sequence[Message], entries: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """What the page draws of a project's requests. Times are seconds since 1970."""
    questions = _open_questions(messages)
    pulls = {pull.agent_id: pull for pull in overview.open_pulls}
    requests = []
    for request in overview.requests:
        members = [member for member in overview.members if member.agent.request_id == request.id]
        agents = []
        for member in members:
            agent = member.agent
            team = [other for other in members if other.agent.manager_id == agent.id]
            waits_for = (sum(other.is_open for other in team), sum(other.agent.id in pulls for other in team))
            state, doing = _state(member, waits_for, questions.get(agent.id), pulls.get(agent.id), entries.get(agent.id, []))
            agents.append(
                {
                    "id": agent.id,
                    "name": agent.name or agent.role,
                    "manager": agent.manager_id,
                    "state": state,
                    "doing": first_line(doing, 300),
                    "task": first_line(member.task.instructions, 400),
                    "pull": pulls[agent.id].url if agent.id in pulls else None,
                    "cost": sum(run.cost_usd or 0 for run in member.runs),
                    "runs": [_run(run, member) for run in member.runs],
                }
            )
        said = [
            {"id": m.id, "at": m.created_at.timestamp(), "from": m.sender, "to": m.recipient, "text": first_line(m.text, 200)}
            for m in messages
            if m.request_id == request.id
        ]
        text = first_line(request.text, 200)
        requests.append({"id": request.id, "text": text, "is_done": request.status == "done", "agents": agents, "messages": said})
    return requests


def _open_questions(messages: Sequence[Message]) -> dict[str, str]:
    """Agent id to what it asked the person, until the person writes to it."""
    questions: dict[str, str] = {}
    for message in messages:
        if message.recipient == PERSON and message.expects_reply:
            questions[message.sender] = message.text
        elif message.sender == PERSON:
            questions.pop(message.recipient, None)
    return questions


def _state(
    member: Member, waits_for: tuple[int, int], question: str | None, pull: Pull | None, entries: list[dict[str, Any]]
) -> tuple[str, str]:
    """How an agent stands, as the page draws it, and in words. ``waits_for`` counts its team's open work and pull requests."""
    agent, run = member.agent, _live_run(member)
    if question and agent.status != "done":
        return "ask", question
    if run:
        return ("review", "Code review") if run.about else ("work", action(entries))
    if agent.failed_starts:
        return "fail", "Cannot prepare its workspace, trying again"
    if agent.status == "blocked":
        return ("ask", member.task.result) if agent.manager_id is None else ("idle", "Waits for its manager to decide")
    if pull and not pull.is_held:
        return "merge", f"Merge {pull.repo} #{pull.number}"
    if agent.status == "done":
        return "done", member.task.result
    reports, merges = waits_for
    if reports or merges:
        number, what = (reports, "report") if reports else (merges, "merge")
        return "idle", f"Waits for {number} {what}{'s' if number > 1 else ''}"
    last = member.runs[-1].result if member.runs else "done"
    if member.is_open and last == "failed":
        return "fail", "Its last run failed, trying again"
    if member.is_open and last in ("crashed", None):
        return "wait", "Was cut off, waits to go on"
    if agent.status == "waiting":
        return "wait", "Waits for a free worker" if agent.manager_id else "Waits to start"
    return ("idle", "Between two runs") if agent.machine else ("wait", "Waits for its turn")


def _live_run(member: Member) -> Run | None:
    """The run that goes on now. Without a machine that holds the agent, it was cut off."""
    return member.runs[-1] if member.runs and member.runs[-1].result is None and member.agent.machine else None


def _run(run: Run, member: Member) -> dict[str, Any]:
    start = run.started_at.timestamp()
    is_live = run is _live_run(member)
    return {
        "start": start,
        "end": None if is_live or run.result is None or run.seconds is None else start + run.seconds,
        "result": run.result or ("working" if is_live else "crashed"),
        "is_review": bool(run.about),
        "error": first_line(run.error, 200),
    }


def action(entries: list[dict[str, Any]]) -> str:
    """What an agent does now, from the newest tool it used."""
    for entry in reversed(entries):
        content = (entry.get("message") or {}).get("content") if entry.get("type") == "assistant" else None
        for block in reversed(content if isinstance(content, list) else []):
            if block.get("type") == "tool_use":
                return _tool(block.get("name") or "", block.get("input") or {})
    return "Thinking"


def _tool(name: str, given: dict[str, Any]) -> str:
    file = PurePath(str(given.get("file_path") or given.get("notebook_path") or "")).name
    if name in ("Edit", "Write", "NotebookEdit"):
        return f"Editing {file}"
    if name == "Read":
        return f"Reading {file}"
    if name == "Bash":
        return str(given.get("description") or "Running a command")
    if name in ("Grep", "Glob"):
        return "Searching the code"
    if name == "ToolSearch":
        return "Looking for a tool"
    return name.rpartition("__")[2].replace("_", " ").capitalize()


def work(entries: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """An agent's newest work, line by line: what it says ("say"), does ("do") and writes ("add"), and what fails ("bad").

    Commands and what they print stay out, because they can hold a secret.
    """
    lines: list[tuple[str, str]] = []
    for entry in entries:
        content = (entry.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if entry.get("type") == "user" and block.get("type") == "tool_result" and block.get("is_error"):
                lines.append(("bad", "That did not work"))
            elif entry.get("type") == "assistant" and block.get("type") == "text":
                lines += [("say", line.replace("**", "")) for line in str(block.get("text") or "").splitlines() if line.strip()]
            elif entry.get("type") == "assistant" and block.get("type") == "tool_use":
                name, given = block.get("name") or "", block.get("input") or {}
                lines.append(("do", _tool(name, given)))
                lines += [("add", line) for line in _written(name, given).splitlines()]
    return [(kind, line if len(line) <= LINE else f"{line[: LINE - 3]}...") for kind, line in lines[-LINES:]]


def _written(name: str, given: dict[str, Any]) -> str:
    field = {"Edit": "new_string", "Write": "content", "NotebookEdit": "new_source"}.get(name)
    file = PurePath(str(given.get("file_path") or "")).name
    if not field or file.startswith(SECRET_FILES) or file.endswith(SECRET_FILES):
        return ""
    return str(given.get(field) or "")

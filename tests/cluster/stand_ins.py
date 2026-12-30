"""Plays GitHub's and Claude's part for test_cluster.py, in a pod of its own: a git server, and a model that follows a script.

The real Claude Code runs in the agents' pods and asks this model. The model remembers nothing: like the real one, it goes by the
conversation it is sent. So an agent that lost its conversation in a crash would start over, and `asked` shows it.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from aiohttp import web

PARTS = 3
REPOS = Path("/tmp/repos")
MAY_FINISH = Path("/tmp/may-finish")  # the test makes this file; until then the workers are in the middle of their task
asked: list[dict] = []  # each command a worker was told to run, and what it printed

PLAN = """# Plan
## Success criteria
""" + "\n".join(f'- [ ] run backend: test "$(cat part-{i}.txt)" = "$(printf \'one\\ntwo\')"' for i in range(1, PARTS + 1))

LOOK_FOR_PASSWORDS = """
env; for p in /proc/[0-9]*; do tr '\\0' '\\n' < $p/environ; tr '\\0' ' ' < $p/cmdline; done
cat /var/run/secrets/kubernetes.io/serviceaccount/token
"""
WAIT = "for i in $(seq 40); do python -c \"import urllib.request as u; u.urlopen('http://stand-ins/may-finish')\" 2>/dev/null && echo {done} && break; sleep 1; done"


def steps(part: str) -> list[str]:
    """A worker's commands. Each prints `step-<n>-done`, which is how the model sees that it is behind it."""
    return [
        f"(cd repos/backend && echo one > part-{part}.txt && git add -A && git commit -qm 'Half of part {part}') && echo step-1-done",
        f"({LOOK_FOR_PASSWORDS}) 2>&1; echo step-2-done",
        f"echo two >> repos/backend/part-{part}.txt && echo step-3-done",  # not committed
        WAIT.format(done="step-4-done"),
    ]


def next_calls(tools: set[str], heard: str) -> list[tuple[str, dict]]:
    """What the model does next, given everything that it was told and that its tools answered. Nothing ends its turn."""
    if "StructuredOutput" in tools:  # the code review
        return [] if "Structured output provided" in heard else [("StructuredOutput", {"problems": [], "suggestions": []})]
    if "mcp__vdept__finish_task" in tools:
        part = re.search(r"Build part (\d)", heard).group(1)
        for number, command in enumerate(steps(part), 1):
            if f"step-{number}-done" not in heard:
                asked.append({"part": part, "step": number})
                return [("Bash", {"command": command})]
        if "Recorded" in heard:
            return []
        return [("mcp__vdept__finish_task", {"status": "done", "summary": f"part {part} is built", "title": f"Part {part}"})]
    if "mcp__vdept__assign_task" in tools:
        if "Plan saved" not in heard:
            return [("mcp__vdept__update_plan", {"markdown": PLAN})]
        if "Assigned " not in heard:
            return [
                ("mcp__vdept__assign_task", {
                    "role": "worker", "task": f"Build part {i}", "name": f"part {i}", "repos": ["backend"], "files": [f"backend/part-{i}.txt"],
                })
                for i in range(1, PARTS + 1)
            ]  # fmt: skip
        if all(f"part {i} is built" in heard for i in range(1, PARTS + 1)) and "Reported done" not in heard:
            return [("mcp__vdept__finish", {"status": "done", "summary": "All parts are on main."})]
    return []


def what_it_heard(messages: list[dict]) -> str:
    """All text and tool results in the conversation, without what the model itself said."""

    def text(content) -> str:
        if isinstance(content, str):
            return content
        return "\n".join(block.get("text") or text(block.get("content") or "") for block in content)

    return "\n".join(text(message["content"]) for message in messages if message["role"] == "user")


def events(calls: list[tuple[str, dict]]):
    usage = {"input_tokens": 1000, "output_tokens": 50}
    message = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "content": [], "usage": usage}
    yield {"type": "message_start", "message": message | {"stop_reason": None, "stop_sequence": None}}
    blocks = [
        ({"type": "tool_use", "id": f"toolu_{id(arguments)}_{i}", "name": name, "input": {}},
         {"type": "input_json_delta", "partial_json": json.dumps(arguments)})
        for i, (name, arguments) in enumerate(calls)
    ] or [({"type": "text", "text": ""}, {"type": "text_delta", "text": "Ready."})]  # fmt: skip
    for index, (block, delta) in enumerate(blocks):
        yield {"type": "content_block_start", "index": index, "content_block": block}
        yield {"type": "content_block_delta", "index": index, "delta": delta}
        yield {"type": "content_block_stop", "index": index}
    yield {"type": "message_delta", "delta": {"stop_reason": "tool_use" if calls else "end_turn", "stop_sequence": None}, "usage": usage}
    yield {"type": "message_stop"}


async def messages(request: web.Request) -> web.Response:
    body = await request.json()
    heard = what_it_heard(body["messages"])
    if leaked := re.findall(r"^.*(?:nats|postgresql)://vd:.*$|^eyJ.*$", heard, re.MULTILINE):
        asked.append({"leaked": leaked})
    calls = next_calls({tool["name"] for tool in body.get("tools") or []}, heard)
    text = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events(calls))
    return web.Response(text=text, content_type="text/event-stream")


async def what_was_asked(_request: web.Request) -> web.Response:
    return web.json_response(asked)


async def may_finish(_request: web.Request) -> web.Response:
    return web.Response(status=200 if MAY_FINISH.exists() else 425)


def make_repos() -> None:
    for name in ("backend", "shared", "context"):
        bare, seed = REPOS / f"{name}.git", REPOS / "seed" / name
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", bare], check=True)
        subprocess.run(["git", "clone", "-q", bare, seed], check=True, stderr=subprocess.DEVNULL)
        (seed / "README.md").write_text(f"{name}\n")
        for command in (
            ["add", "-A"],
            ["-c", "user.name=t", "-c", "user.email=t@x", "commit", "-qm", "init"],
            ["push", "-q", "origin", "HEAD:main"],
        ):
            subprocess.run(["git", *command], cwd=seed, check=True)


if __name__ == "__main__":
    make_repos()
    subprocess.Popen(["git", "daemon", "--reuseaddr", "--export-all", "--enable=receive-pack", f"--base-path={REPOS}", str(REPOS)])
    app = web.Application(client_max_size=2**26)
    app.add_routes([web.post("/v1/messages", messages), web.get("/may-finish", may_finish), web.get("/asked", what_was_asked)])
    web.run_app(app, port=8080, print=None)

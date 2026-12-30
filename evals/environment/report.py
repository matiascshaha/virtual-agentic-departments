"""What the agents did, for the eval log: prints {"run_log": ..., "sessions": {name: transcript}, "commands": ..., "tracked": {...}}.

An agent's transcript is its session in the department's records, which holds all of its runs. A code review keeps
no session there, so its transcript comes from the file that Claude Code saves.
`commands` is what the agents ran, for the judge of what the report claims.
`tracked` is what the trial took: time, cost, agents, turns, tool calls and tokens, how much a manager had in its context at
most, and which skills the managers read. The plan token is blanked out wherever an agent printed it.

    python report.py RUN_LOG REQUEST_ID
"""

import asyncio
import json
import os
import sys
from pathlib import Path

import yaml

from vdept.messages.naming import Names
from vdept.records.postgres import open_records

COMMAND = 1000  # characters kept of each command or tool result: its start and its end
FAILURE = 300  # characters kept of the output of a command that failed
VD_TOOL = "mcp__vdept__"
BLOCK = 4000  # characters kept of each message or tool result
DEPT = Path("/srv/dept")
INPUT_TOKENS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def render(entry: dict) -> list[str]:
    message = entry.get("message") or {}
    lines = []
    for block in blocks_of(message):
        kind = block.get("type")
        if kind == "text":
            text = block["text"]
        elif kind == "tool_use":
            text = f"{block['name']} {json.dumps(block['input'])}"
        elif kind == "tool_result":
            text = block["content"] if isinstance(block.get("content"), str) else json.dumps(block.get("content"))
        else:
            continue
        lines.append(f"[{message.get('role')} {kind}] {text[:BLOCK]}")
    return lines


def blocks_of(message: dict) -> list[dict]:
    content = message.get("content")
    return [{"type": "text", "text": content}] if isinstance(content, str) else content or []


def commands(entries: list[dict]) -> list[str]:
    """Each shell command and whether it worked, and what each of the department's own tools said: check_criteria runs checks too."""
    blocks = [block for entry in entries for block in blocks_of(entry.get("message") or {})]
    results = {block["tool_use_id"]: block for block in blocks if block.get("type") == "tool_result"}
    lines = []
    for block in blocks:
        if block.get("type") != "tool_use" or block["name"] != "Bash" and not block["name"].startswith(VD_TOOL):
            continue
        result = results.get(block["id"], {})
        status = "failed" if result.get("is_error") else "ok" if result else "cut off"
        said = block["input"].get("command", "") if block["name"] == "Bash" else f"{block['name'].removeprefix(VD_TOOL)}: {text_of(result)}"
        lines.append(f"{status}: {shortened(said)}")
        if status == "failed" and block["name"] == "Bash":
            lines.append(f"  it ended with: {text_of(result)[-FAILURE:]}")
    return lines


def text_of(result: dict) -> str:
    return "\n".join(block.get("text", "") for block in blocks_of(result))


def shortened(command: str) -> str:
    return command if len(command) <= COMMAND else f"{command[: COMMAND // 2]} [...] {command[-COMMAND // 2 :]}"


def usage(entries: list[dict]) -> dict[str, int | list[str]]:
    """Claude Code saves one entry for each block of a reply, all with the reply's id and its token counts."""
    replies: dict[str, dict] = {}
    tools: set[str] = set()
    for entry in entries:
        message = entry.get("message") or {}
        if entry.get("type") != "assistant" or not message.get("id"):
            continue
        replies[message["id"]] = message.get("usage") or {}
        tools |= {block["id"] for block in blocks_of(message) if block.get("type") == "tool_use"}
    return {
        "turns": len(replies),
        "tool_calls": len(tools),
        "input_tokens": sum(reply.get(kind) or 0 for reply in replies.values() for kind in INPUT_TOKENS),
        "models": sorted({m["model"] for m in (entry.get("message") or {} for entry in entries) if m.get("model")}),
        "output_tokens": sum(reply.get("output_tokens") or 0 for reply in replies.values()),
    }


def largest_context(entries: list[dict]) -> int:
    """The most tokens that the model was given for one reply."""
    replies = [entry["message"].get("usage") or {} for entry in entries if entry.get("type") == "assistant" and entry.get("message")]
    return max((sum(reply.get(kind) or 0 for kind in INPUT_TOKENS) for reply in replies), default=0)


def skills_read(entries: list[dict]) -> list[str]:
    """Claude Code names a skill <folder>:<skill>."""
    blocks = [block for entry in entries for block in blocks_of(entry.get("message") or {})]
    used = [block["input"].get("skill", "") for block in blocks if block.get("type") == "tool_use" and block["name"] == "Skill"]
    return sorted({skill.rpartition(":")[2] for skill in used})


async def from_records(request_id: str) -> tuple[dict, dict[str, list[dict]]]:
    project = yaml.safe_load((DEPT / "project.yaml").read_text())["project"]
    records = await open_records(os.environ["VD_DATABASE"], Names(project).schema)
    try:
        members = (await records.overview(request_id)).members
        sessions: dict[str, list[dict]] = {}
        by_managers: list[dict] = []
        for member in members:
            for part in await records.session_parts(member.agent.id):
                entries = await records.load_session(member.agent.id, part) or []
                sessions[f"{member.agent.label} {part}"] = entries
                if member.agent.role == "manager":
                    by_managers += entries
    finally:
        await records.aclose()
    runs = [run for member in members for run in member.runs]
    tracked = {
        "cost_usd": round(sum(run.cost_usd or 0 for run in runs), 4),
        "agents": len(members),
        "workers": sum(member.agent.role != "manager" for member in members),
        "manager_context": largest_context(by_managers),
        "manager_skills": skills_read(by_managers),
        "runs": len(runs),
        "code_reviews": sum(run.about == "code review" for run in runs),
        "run_errors": [f"{run.role}: {run.error[:500]}" for run in runs if run.error],
    }
    return tracked, sessions


def saved_files() -> dict[str, list[dict]]:
    files = sorted((Path.home() / ".claude" / "projects").rglob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    return {f"{p.parent.name}/{p.stem}": [json.loads(line) for line in p.read_text().splitlines() if line.strip()] for p in files}


async def main(run_log: str, request_id: str) -> None:
    tracked, sessions = await from_records(request_id)
    known = {entry.get("uuid") for entries in sessions.values() for entry in entries if entry.get("uuid")}
    for name, entries in saved_files().items():
        if not known & {entry.get("uuid") for entry in entries}:
            sessions[f"code review {name}"] = entries
    tracked |= usage([entry for entries in sessions.values() for entry in entries])
    transcripts = {
        name: "\n\n".join(line for entry in entries if entry.get("type") in ("user", "assistant") for line in render(entry))
        for name, entries in sessions.items()
    }
    ran = "\n".join(line for name, entries in sessions.items() for line in [f"## {name}", *commands(entries)])
    log = Path(run_log)
    tail = log.read_text()[-20000:] if log.exists() else ""
    output = json.dumps({"run_log": tail, "sessions": transcripts, "commands": ran, "tracked": tracked})
    token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
    print(output.replace(token, "[plan token]") if token else output)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))

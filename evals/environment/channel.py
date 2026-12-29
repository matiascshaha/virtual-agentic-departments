"""The person's side of the department in a trial: what `vd ask`, `vd reply` and `vd status` do, in a
form the eval can read (evals/README.md).

    python channel.py send TEXT              prints the request id
    python channel.py watch REQUEST_ID       prints every message for the person, one JSON per line, until it is stopped
    python channel.py reply TO TEXT          answers an agent, or follows up on a request
    python channel.py at-work REQUEST_ID     prints how many workers are at work now
    python channel.py turns-lost REQUEST_ID  right after a crash: for each worker, how many of its model turns were not saved
    python channel.py cost REQUEST_ID        prints what the finished runs cost so far, in dollars
"""

import asyncio
import json
import os
import sys
from pathlib import Path

import yaml

from vdept.backends.nats import nats_backend
from vdept.channels.terminal import outbox, send_reply, send_request
from vdept.messages.naming import Names, session_id
from vdept.records.base import MAIN, Records
from vdept.records.postgres import open_records

DEPT = Path("/srv/dept")
NATS = "nats://nats:4222"


async def at_work(records: Records, request_id: str) -> list[str]:
    members = (await records.overview(request_id)).members
    return [member.agent.id for member in members if member.agent.role != "manager" and member.state == "working"]


async def turns_lost(records: Records, agent_id: str) -> int:
    """Claude Code writes each reply to a file on the machine at once. What is there and not in the records is gone with the machine."""
    lines = [
        json.loads(line)
        for file in (Path.home() / ".claude" / "projects").rglob(f"{session_id(agent_id)}.jsonl")
        for line in file.read_text().splitlines()
        if line.endswith("}")  # the kill can cut the last one off
    ]
    if not replies(lines):
        raise SystemExit(f"{agent_id} has no turns on this machine, so nothing shows what it lost")
    return len(replies(lines) - replies(await records.load_session(agent_id, MAIN) or []))


def replies(entries: list[dict]) -> set[str]:
    return {entry["message"]["id"] for entry in entries if entry.get("type") == "assistant"}


async def main(command: str, *args: str) -> None:
    project = yaml.safe_load((DEPT / "project.yaml").read_text())["project"]
    names = Names(project)
    backend = await nats_backend(NATS, names, await open_records(os.environ["VD_DATABASE"], names.schema))
    try:
        if command == "send":
            print(await send_request(backend, names, "manager", args[0]))
        elif command == "reply":
            await send_reply(backend, names, ["manager"], args[0], args[1])
        elif command == "watch":
            async for env in outbox(backend.bus, names, args[0], from_start=True):
                print(env.model_dump_json(by_alias=True), flush=True)
        elif command == "cost":
            overview = await backend.records.overview(args[0])
            print(sum(run.cost_usd or 0 for member in overview.members for run in member.runs))
        elif command == "at-work":
            print(len(await at_work(backend.records, args[0])))
        elif command == "turns-lost":
            print(json.dumps([await turns_lost(backend.records, agent_id) for agent_id in await at_work(backend.records, args[0])]))
        else:
            raise SystemExit(f"unknown command {command!r}")
    finally:
        await backend.close()


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))

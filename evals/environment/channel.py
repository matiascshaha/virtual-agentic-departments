"""The person's side of the department in a trial: what `vd ask`, `vd reply` and `vd status` do, in a
form the eval can read (evals/README.md).

    python channel.py send TEXT              prints the request id
    python channel.py watch REQUEST_ID       prints every message for the person, one JSON per line, until it is stopped
    python channel.py reply TO TEXT          answers an agent, or follows up on a request
    python channel.py at-work REQUEST_ID     prints how many workers are at work now
    python channel.py cost REQUEST_ID        prints what the finished runs cost so far, in dollars
"""

import asyncio
import os
import sys
from pathlib import Path

import yaml

from vdept.backends.nats import nats_backend
from vdept.channels.terminal import outbox, send_reply, send_request
from vdept.messages.naming import Names
from vdept.records.postgres import open_records

DEPT = Path("/srv/dept")
NATS = "nats://nats:4222"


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
            members = (await backend.records.overview(args[0])).members
            print(sum(member.agent.role != "manager" and member.state == "working" for member in members))
        else:
            raise SystemExit(f"unknown command {command!r}")
    finally:
        await backend.close()


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))

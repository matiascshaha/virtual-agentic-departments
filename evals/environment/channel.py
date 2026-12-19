"""The person's side of the department in a trial: what `vd ask` and `vd reply` do, in a form
the eval can read (evals/README.md).

    python channel.py send TEXT              prints the request id
    python channel.py watch REQUEST_ID       prints every message for the person, one JSON per line,
                                             until the request is done
    python channel.py reply AGENT TEXT       answers a question
"""

import asyncio
import os
import sys
from pathlib import Path

import yaml

from vdept.backends.nats import nats_backend
from vdept.channels.terminal import NobodyToTell, is_final, outbox, send_reply, send_request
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
            try:
                await send_reply(backend, names, ["manager"], args[0], args[1])
            except NobodyToTell as e:  # it did not wait for the answer
                print(e)
        elif command == "watch":
            async for env in outbox(backend.bus, names, args[0], from_start=True):
                print(env.model_dump_json(by_alias=True), flush=True)
                if is_final(env):
                    break
        else:
            raise SystemExit(f"unknown command {command!r}")
    finally:
        await backend.close()


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))

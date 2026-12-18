"""`vd run` and `vd ask`, as a person types them."""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

from conftest import make_backend
from typer.testing import CliRunner

from vdept import cli
from vdept.department.config import load_project
from vdept.messages.envelope import Envelope
from vdept.messages.naming import Names


def test_run_takes_a_relative_workdir(department: Path, tmp_path: Path, monkeypatch):
    """Git runs inside the workspaces, so a path relative to where `vd run` started would not be found there."""
    given = []

    async def fake_run(*args):
        given.append(args[-1])

    monkeypatch.setattr(cli, "_run", fake_run)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli.app, ["run", "-p", str(department), "--workdir", "work"])
    assert result.exit_code == 0, result.output
    assert given == [(tmp_path / "work").resolve()]


async def test_ask_ends_without_an_error_when_the_request_is_done(request, department: Path, nats_url: str, database: str):
    assert load_project(department).project == "demo", "the project make_backend opens"
    names = Names("demo")
    backend = await make_backend(request, "real")
    command = ["ask", "Add it", "-p", str(department), "--nats", nats_url, "--database", database]
    ask = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "from vdept.cli import app; app()", *command,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    try:
        sent = (await asyncio.wait_for(ask.stdout.readline(), 20)).decode()
        request_id = re.search(r"req-\w+", sent).group()
        done = Envelope(type="task.done", request_id=request_id, from_="manager", to="human", payload={"summary": "Added it."})
        reading = asyncio.create_task(ask.communicate())
        async with asyncio.timeout(20):
            while not reading.done():  # again until it listens
                await backend.bus.publish(names.humans_outbox, done.to_bytes())
                await asyncio.wait([reading], timeout=0.2)
        out, err = await reading
    finally:
        if ask.returncode is None:
            ask.kill()
        await backend.close()
    assert "Added it." in out.decode()
    assert (ask.returncode, err.decode()) == (0, "")

"""The database's and the bus's passwords stay with VD's own process (R48)."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys

import pytest
from conftest import _free_port

from vdept.backends import nats
from vdept.messages.naming import Names
from vdept.passwords import without_password
from vdept.records.memory import MemoryRecords

AGENT = "env; cat /proc/$PPID/environ; cat /proc/$PPID/mem"


@pytest.mark.skipif(sys.platform != "linux" or os.getuid() == 0, reason="needs Linux, and a user that is not root, as in the images")
@pytest.mark.parametrize("is_hidden", [False, True])
def test_a_shell_that_vd_starts_cannot_find_a_password(is_hidden):
    program = f"import subprocess\nfrom vdept import passwords\nif {is_hidden}: passwords.keep_from_agents()\n"
    program += f"subprocess.run(['sh', '-c', {AGENT!r}])"
    env = os.environ | {"VD_DATABASE": "postgresql://vd:pw-one@db/vd", "VD_NATS": "nats://vd:pw-two@bus", "GH_TOKEN": "for-the-agent"}
    seen = subprocess.run([sys.executable, "-c", program], env=env, capture_output=True).stdout.decode(errors="replace")
    assert "for-the-agent" in seen
    assert ("pw-one" in seen, "pw-two" in seen) == ((False, False) if is_hidden else (True, True))


def test_messages_name_the_server_without_the_password():
    assert without_password("nats://vd:secret@bus:4222,nats://vd:secret@bus-2:4222") == "nats://bus:4222,nats://bus-2:4222"
    assert without_password("nats://localhost:4222") == "nats://localhost:4222"


async def test_a_wrong_nats_password_is_named_instead_of_tried_forever(monkeypatch):
    binary, port = shutil.which("nats-server"), _free_port()
    if binary is None:
        pytest.skip("nats-server not installed")
    monkeypatch.setattr(nats, "CONNECT_SECONDS", 1.0)
    command = [binary, "-a", "127.0.0.1", "-p", str(port), "--user", "vd", "--pass", "right"]
    server = await asyncio.create_subprocess_exec(*command, stderr=asyncio.subprocess.PIPE)
    try:
        await asyncio.wait_for(server.stderr.readuntil(b"Server is ready"), 10)
        with pytest.raises(nats.BackendUnavailable, match="does not let VD in") as refused:
            await nats.nats_backend(f"nats://vd:wrong@127.0.0.1:{port}", Names("demo"), MemoryRecords())
        assert "wrong" not in str(refused.value)
    finally:
        server.kill()
        await server.communicate()

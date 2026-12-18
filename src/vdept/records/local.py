"""A Postgres for this machine only: the one installed here, or else the official Docker image.

It has no password and answers only on this machine, like the local NATS server.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import signal
import subprocess
from pathlib import Path

import asyncpg

IMAGE = "postgres:18-alpine"
PORT = 5442  # not 5432, where a Postgres of your own may already answer


class NoPostgres(Exception):
    """Neither Postgres nor a running Docker is on this machine."""


def local_url(port: int = PORT) -> str:
    return f"postgresql://postgres@127.0.0.1:{port}/postgres"


def start_postgres(store: Path, port: int = PORT) -> subprocess.Popen:
    """``store`` is where its data goes, or what the Docker volume with its data is named after. Its log is next to it."""
    store = store.resolve()
    store.parent.mkdir(parents=True, exist_ok=True)
    command = _command(store, port)
    with store.with_suffix(".log").open("wb") as log:
        return subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)


def stop_postgres(process: subprocess.Popen) -> None:
    process.send_signal(signal.SIGINT)  # to Postgres this means: drop the connections and stop now, cleanly
    process.wait(30)


async def wait_until_ready(process: subprocess.Popen, port: int = PORT, seconds: float = 60) -> bool:
    deadline = asyncio.get_running_loop().time() + seconds
    while process.poll() is None and asyncio.get_running_loop().time() < deadline:
        try:
            await (await asyncpg.connect(local_url(port), timeout=5)).close()
            return True
        except (OSError, TimeoutError, asyncpg.PostgresError):
            await asyncio.sleep(0.2)
    return False


def volume_name(store: Path) -> str:
    return "vd-postgres-" + hashlib.sha256(str(store.resolve()).encode()).hexdigest()[:10]


def _command(store: Path, port: int) -> list[str]:
    if shutil.which("initdb") and shutil.which("postgres"):
        if not (store / "PG_VERSION").exists():
            subprocess.run(["initdb", "-D", str(store), "-U", "postgres", "-A", "trust", "-E", "UTF8"], check=True, capture_output=True)
        return ["postgres", "-D", str(store), "-p", str(port), "-c", "listen_addresses=127.0.0.1", "-c", "unix_socket_directories="]
    if shutil.which("docker") is None or subprocess.run(["docker", "info"], capture_output=True).returncode:
        raise NoPostgres("VD keeps its records in Postgres. Start Docker, or install Postgres (macOS: `brew install postgresql@18`).")
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode:
        subprocess.run(["docker", "pull", IMAGE], check=True)  # the first time only, and before the clock of a start runs
    name = volume_name(store)
    return [
        "docker", "run", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:5432",
        "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-v", f"{name}:/var/lib/postgresql", IMAGE,
    ]  # fmt: skip

from __future__ import annotations

import asyncio
import re
import shutil
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from importlib import resources
from pathlib import Path

import asyncpg
import pytest
import yaml

from vdept.backends.memory import memory_backend
from vdept.backends.nats import nats_backend
from vdept.harness.scripted import ScriptedHarness
from vdept.messages.naming import Names
from vdept.records.local import NoPostgres, local_url, start_postgres, stop_postgres, volume_name, wait_until_ready
from vdept.records.postgres import open_records
from vdept.runtime.department import load_runtime


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_bare_repo(base: Path, name: str, files: dict[str, str]) -> Path:
    """A bare 'remote' repo with one commit on main."""
    bare = base / "remotes" / f"{name}.git"
    bare.mkdir(parents=True)
    git(bare, "init", "-q", "--bare", "-b", "main")
    seed = base / "seed" / name
    seed.mkdir(parents=True)
    git(seed, "init", "-q", "-b", "main")
    for path, text in files.items():
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_text(text)
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=seed", "-c", "user.email=seed@x", "commit", "-q", "-m", "init")
    git(seed, "remote", "add", "origin", str(bare))
    git(seed, "push", "-q", "origin", "main")
    return bare


def read_remote_file(bare: Path, branch: str, path: str) -> str | None:
    result = subprocess.run(["git", "show", f"{branch}:{path}"], cwd=bare, capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else None


@pytest.fixture
def department(tmp_path: Path) -> Path:
    """The init template, with backend, shared-library and context repos as local bare repos."""
    root = tmp_path / "dept"
    template = resources.files("vdept") / "templates" / "department"
    with resources.as_file(template) as src:
        shutil.copytree(src, root)
    repos = {
        "backend": make_bare_repo(tmp_path, "backend", {"README.md": "backend\n"}),
        "shared": make_bare_repo(tmp_path, "shared", {"README.md": "shared\n"}),
        "context": make_bare_repo(tmp_path, "context", {"README.md": "context\n"}),
    }
    for agent in root.glob("agents/*.md"):  # the tests do not read GitHub, so without the linked skills
        agent.write_text(re.sub(r"\nskills:(\n  - https://.*)+", "", agent.read_text()))
    project = yaml.safe_load((root / "project.yaml").read_text().replace("__PROJECT__", "demo"))
    project["repos"] = [{"name": n, "url": str(p)} for n, p in repos.items()]
    project["shared_library"] = "shared"
    project["context_repo"] = "context"
    project["routes"] = []
    (root / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    return root


def add_agent(root: Path, name: str, purpose: str = "A second kind of worker, for tests.") -> None:
    """Add a worker agent and list it in project.yaml."""
    (root / "agents" / f"{name}.md").write_text(f"---\nname: {name}\npurpose: {purpose}\naccepts: A task.\n---\n\nYou do tasks.\n")
    project = yaml.safe_load((root / "project.yaml").read_text())
    project["agents"].append(name)
    (root / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))


def edit_header(root: Path, agent: str, lines: str) -> None:
    """Add lines to the header of an agent's file."""
    path = root / "agents" / f"{agent}.md"
    path.write_text(path.read_text().replace("\n---\n", f"\n{lines}\n---\n", 1))


REVIEWER = "---\nname: reviewer\npurpose: Reviews pull requests.\naccepts: Nothing.\nkind: reviewer\nmax_budget_usd: 15\n---\n\nWe care most about money.\n"


def add_reviewer(department: Path) -> None:
    """Add the agent that reviews pull requests (R40)."""
    (department / "agents" / "reviewer.md").write_text(REVIEWER)
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["agents"].append("reviewer")
    project["pull_reviews"] = {"app_id": 77, "trusted_authors": ["acme-department[bot]", "ana"]}
    (department / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))


@pytest.fixture
def remotes(department: Path) -> Path:
    return department.parent / "remotes"


def _insists(script):
    """Many scripts tell the person their whole prompt, for a test to look at. VD sends such a message back once (R69)."""

    async def run(request, call):
        async def again(tool_name: str, **args) -> str:
            text = await call(tool_name, **args)
            return await call(tool_name, **args) if text.startswith("ERROR: Not sent yet.") else text

        return await script(request, again)

    return run


def make_runtime(root: Path, scripts: dict, backend=None, insists: bool = True, **kwargs):
    scripts = {name: _insists(script) for name, script in scripts.items()} if insists else scripts
    backend = backend or memory_backend(lock_seconds=kwargs.pop("lock_seconds", 30.0))
    harness = ScriptedHarness(scripts, answers=lambda question: {"problems": [], "suggestions": []})  # every code review passes
    defaults = dict(renew_every=0.2, poll_timeout=0.1, retry_base=0.05, place_every=0.05)
    defaults.update(kwargs)
    rt = load_runtime(root, backend, harness, root.parent / "work", **defaults)
    return rt, harness


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def nats_url(tmp_path: Path):
    binary = shutil.which("nats-server")
    if binary is None:
        pytest.skip("nats-server not installed")
    port = _free_port()
    proc = subprocess.Popen(
        [binary, "-js", "-a", "127.0.0.1", "-p", str(port), "-sd", str(tmp_path / "js")],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 10
    while time.time() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    yield f"nats://127.0.0.1:{port}"
    proc.terminate()
    proc.wait(5)


def _run(coroutine):
    """Run it to the end, also when the caller is inside an event loop."""
    with ThreadPoolExecutor(1) as thread:
        return thread.submit(asyncio.run, coroutine).result()


@pytest.fixture(scope="session")
def postgres(tmp_path_factory):
    """One server for the whole run, because starting it takes seconds."""
    store, port = tmp_path_factory.mktemp("records") / "postgres", _free_port()
    try:
        process = start_postgres(store, port)
    except NoPostgres as e:
        pytest.skip(str(e))
    try:
        assert _run(wait_until_ready(process, port)), store.with_suffix(".log").read_text()
        yield local_url(port)
    finally:
        stop_postgres(process)
        if shutil.which("docker"):
            subprocess.run(["docker", "volume", "rm", "-f", volume_name(store)], capture_output=True)


@pytest.fixture
def database(postgres):
    """The url of a database without tables."""
    yield postgres

    async def drop() -> None:
        db = await asyncpg.connect(postgres)
        for row in await db.fetch("select nspname from pg_namespace where nspname like 'vd\\_%'"):
            await db.execute(f'drop schema "{row["nspname"]}" cascade')
        await db.close()

    _run(drop())


async def make_backend(request, kind: str, lock_seconds: float = 30.0, ack_wait: float = 60.0):
    """In memory, or "real": NATS and Postgres."""
    if kind == "memory":
        return memory_backend(lock_seconds=lock_seconds, ack_wait=ack_wait)
    names = Names("demo")
    records = await open_records(request.getfixturevalue("database"), names.schema, lock_seconds)
    return await nats_backend(request.getfixturevalue("nats_url"), names, records, ack_wait=ack_wait)


@pytest.fixture
def on_github(department: Path, remotes: Path, monkeypatch):
    from fake_github import FakeGitHub

    from vdept import github

    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{remotes}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/acme/")
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["repos"][0]["url"] = "github.com/acme/backend"
    (department / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    fake = FakeGitHub(remotes)
    monkeypatch.setattr(github, "gh", fake)
    return fake


@pytest.fixture
def organization(department: Path, remotes: Path, on_github):
    """The department names only the organization, which has the same repos, with the context repo under its default name."""
    project = yaml.safe_load((department / "project.yaml").read_text())
    for key in ("repos", "shared_library", "context_repo"):
        del project[key]
    (department / "project.yaml").write_text(yaml.safe_dump(project | {"github_org": "acme"}, sort_keys=False))
    make_bare_repo(department.parent, "vd-context", {"README.md": "plans\n"})
    for name in ("backend", "shared", "vd-context"):
        on_github.add_repo(name)
    return on_github

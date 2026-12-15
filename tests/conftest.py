from __future__ import annotations

import shutil
import socket
import subprocess
import time
from importlib import resources
from pathlib import Path

import pytest
import yaml

from vdept.backends.memory import memory_backend
from vdept.harness.scripted import ScriptedHarness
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
    project = yaml.safe_load((root / "project.yaml").read_text().replace("__PROJECT__", "demo"))
    project["repos"] = [{"name": n, "url": str(p)} for n, p in repos.items()]
    project["shared_library"] = "shared"
    project["context_repo"] = "context"
    project["routes"] = []
    (root / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    return root


def add_agent(root: Path, name: str, purpose: str = "A second kind of worker, for tests.") -> None:
    """Add a worker agent folder and list it in project.yaml."""
    folder = root / "agents" / name
    folder.mkdir(parents=True)
    (folder / "soul.md").write_text(f"---\nname: {name}\npurpose: {purpose}\naccepts: A task.\n---\n\nYou do tasks.\n")
    (folder / "agents.md").write_text("Do the task.\n")
    project = yaml.safe_load((root / "project.yaml").read_text())
    project["agents"].append(name)
    (root / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))


@pytest.fixture
def remotes(department: Path) -> Path:
    return department.parent / "remotes"


def make_runtime(root: Path, scripts: dict, backend=None, **kwargs):
    backend = backend or memory_backend(lease_ttl=kwargs.pop("lease_ttl", 30.0))
    harness = ScriptedHarness(scripts)
    defaults = dict(renew_every=0.2, poll_timeout=0.1, retry_base=0.05)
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


@pytest.fixture
def made(tmp_path: Path) -> Path:
    """A fresh commons (R10), made with `vd commons init`."""
    from vdept.commons import authoring

    root = tmp_path / "agent-commons"
    root.mkdir()
    authoring.init(root, "agent-commons", "Matias")
    return root


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """An empty bare repo to publish a commons to."""
    bare = tmp_path / "remotes" / "agent-commons.git"
    bare.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main"], cwd=bare, check=True)
    return bare


@pytest.fixture
def on_github(department: Path, remotes: Path, monkeypatch):
    from fake_github import BOT, FakeGitHub

    from vdept import github

    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{remotes}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/acme/")
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["repos"][0]["url"] = "github.com/acme/backend"
    project["review"] = {"trusted_authors": [BOT, "ana"]}
    (department / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    fake = FakeGitHub(remotes)
    monkeypatch.setattr(github, "gh", fake)
    return fake

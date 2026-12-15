"""vd build and vd push (R17, R18), with Docker recorded instead of run.

VD_DOCKER=1 also builds the template department with a real Docker daemon.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import git
from test_commons import add_mcp, configure_commons, publish, write_json
from typer.testing import CliRunner

from vdept.cli import app
from vdept.commons import authoring
from vdept.department.registry import REGISTRY_PATH, compile_registry, write_registry
from vdept.department.validate import validate
from vdept.deploy import images


class Recorder:
    """Stands in for docker: records each call, and what each build context held."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.contexts: list[dict[str, str]] = []

    def __call__(self, args: list[str], cwd: Path | None) -> None:
        self.calls.append(args)
        if args[0] == "build":
            self.contexts.append({str(p.relative_to(cwd)): p.read_text() for p in cwd.rglob("*") if p.is_file() and p.suffix != ".pyc"})


def load(root: Path):
    dept, issues = validate(root)
    assert issues == []
    write_registry(root, compile_registry(dept.project, dept.agents))
    return dept


def commit_all(root: Path) -> str:
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q", "-m", "dept")
    return git(root, "rev-parse", "--short=12", "HEAD").strip()


def test_version_is_the_git_commit_and_marks_local_changes(department):
    (department / ".gitignore").write_text(".vdept/\n")
    sha = commit_all(department)
    lib = images.library_tag()
    assert re.fullmatch(r"vd[0-9][A-Za-z0-9_.-]*-[0-9a-f]{8}", lib)
    assert images.image_version(department) == f"{sha}-{lib}"
    (department / "deploy" / "chart").mkdir(parents=True)
    (department / "deploy" / "chart" / "values.yaml").write_text("project: demo\n")
    assert images.image_version(department) == f"{sha}-{lib}"  # the generated chart is not in the images
    (department / "agents" / "worker" / "agents.md").write_text("changed\n")
    assert images.image_version(department) == f"{sha}-dirty-{lib}"
    assert images.image_version(department, "1.2.3") == "1.2.3"
    with pytest.raises(images.ImageError, match="not a valid image tag"):
        images.image_version(department, "bad tag")


def test_a_library_change_gives_a_new_version(department, monkeypatch):
    """Upgrading or editing the library must change the tag, or the cluster keeps the old images."""
    (department / ".gitignore").write_text(".vdept/\n")
    commit_all(department)
    before = images.image_version(department)
    images.library_tag.cache_clear()
    monkeypatch.setattr(images, "BASE_DOCKERFILE", images.BASE_DOCKERFILE + "# changed\n")
    try:
        assert images.image_version(department) != before
    finally:
        images.library_tag.cache_clear()


def test_version_needs_a_commit_or_a_flag(tmp_path):
    with pytest.raises(images.ImageError, match="pass --version"):
        images.image_version(tmp_path)


def test_registry_comes_from_the_flag_or_the_environment(monkeypatch):
    monkeypatch.delenv("VD_REGISTRY", raising=False)
    assert images.resolve_registry(None) is None
    assert images.resolve_registry("ghcr.io/me/") == "ghcr.io/me"
    monkeypatch.setenv("VD_REGISTRY", "europe-docker.pkg.dev/p/r")
    assert images.resolve_registry(None) == "europe-docker.pkg.dev/p/r"
    with pytest.raises(images.ImageError):
        images.resolve_registry("not a registry")


def test_build_makes_the_base_then_one_image_per_agent(department):
    dept = load(department)
    docker = Recorder()
    built = images.build(dept, "abc123", "ghcr.io/me", docker=docker, log=lambda _: None)

    assert [(i.agent, i.local, i.remote) for i in built] == [
        ("manager", "demo-manager:abc123", "ghcr.io/me/demo-manager:abc123"),
        ("reviewer", "demo-reviewer:abc123", "ghcr.io/me/demo-reviewer:abc123"),
        ("worker", "demo-worker:abc123", "ghcr.io/me/demo-worker:abc123"),
    ]
    base_call, *agent_calls = docker.calls
    base = base_call[2]
    assert base.startswith("vdept-base:")
    base_ctx = docker.contexts[0]
    assert "vdept/cli.py" in base_ctx and "USER agent" in base_ctx["Dockerfile"]
    assert any(line.startswith("claude-agent-sdk==") for line in base_ctx["requirements.txt"].splitlines())

    assert agent_calls[0] == [
        "build",
        "--build-arg",
        f"BASE={base}",
        "--tag",
        "demo-manager:abc123",
        "--tag",
        "ghcr.io/me/demo-manager:abc123",
        ".",
    ]
    manager_ctx = docker.contexts[1]
    assert '"--role", "manager"' in manager_ctx["Dockerfile"]
    assert {"dept/project.yaml", "dept/agents/manager/soul.md", "dept/agents/worker/soul.md", f"dept/{REGISTRY_PATH}"} <= set(manager_ctx)


def test_the_base_tag_is_stable_for_the_same_library(department):
    dept = load(department)
    first, second = Recorder(), Recorder()
    images.build(dept, "v1", docker=first, log=lambda _: None)
    images.build(dept, "v2", docker=second, log=lambda _: None)
    assert first.calls[0] == second.calls[0]


def test_an_agent_dockerfile_builds_on_top_of_its_image(department):
    (department / "agents" / "worker" / "Dockerfile").write_text("ARG BASE\nFROM ${BASE}\nUSER root\nRUN true\nUSER agent\n")
    dept = load(department)
    docker = Recorder()
    images.build(dept, "v1", agents=["worker"], docker=docker, log=lambda _: None)
    _, core, custom = docker.calls
    assert core[-3:] == ["--tag", "demo-worker:v1-core", "."]
    assert custom[:3] == ["build", "--build-arg", "BASE=demo-worker:v1-core"]
    assert custom[3:5] == ["--tag", "demo-worker:v1"] and custom[-3] == "--file"
    assert "dept/agents/worker/Dockerfile" not in docker.contexts[1]  # only the extra layer uses it


def test_git_in_the_images_pushes_with_gh_token():
    """In a cluster there is no keychain: git gets GitHub credentials from GH_TOKEN through gh (R23)."""
    with images.base_context() as (ctx, _):
        dockerfile = (ctx / "Dockerfile").read_text()
    assert "git config --system credential.https://github.com.helper '!gh auth git-credential'" in dockerfile
    assert dockerfile.index("credential.https://github.com.helper") < dockerfile.index("USER agent")


def test_unknown_agent_is_refused(department):
    with pytest.raises(images.ImageError, match="Unknown agents: nope"):
        images.build(load(department), "v1", agents=["nope"], docker=Recorder(), log=lambda _: None)


def test_push_tags_for_the_registry_then_pushes(department):
    docker = Recorder()
    images.push(load(department), "v1", "ghcr.io/me", agents=["worker"], docker=docker, log=lambda _: None)
    assert docker.calls == [["tag", "demo-worker:v1", "ghcr.io/me/demo-worker:v1"], ["push", "ghcr.io/me/demo-worker:v1"]]


def test_push_without_a_registry_fails(department, monkeypatch):
    monkeypatch.delenv("VD_REGISTRY", raising=False)
    result = CliRunner().invoke(app, ["push", "-p", str(department), "--version", "v1"])
    assert result.exit_code == 1
    assert "No registry set" in result.output


def test_build_stops_on_validation_errors(department):
    (department / "agents" / "worker" / "soul.md").unlink()
    result = CliRunner().invoke(app, ["build", "-p", str(department), "--version", "v1"])
    assert result.exit_code == 1
    assert "error" in result.output


@pytest.mark.skipif(
    not os.environ.get("VD_DOCKER") or not shutil.which("docker"), reason="set VD_DOCKER=1 to build with a real Docker daemon"
)
def test_real_build(department):
    dept = load(department)
    images.build(dept, "test", agents=["worker"], log=lambda _: None)
    out = subprocess.run(
        ["docker", "run", "--rm", "demo-worker:test", "vd", "validate", "--path", "/dept"], capture_output=True, text=True, check=False
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert "OK: 2 agents" in out.stdout


# The commons, baked into the images (R10)


def tools_plugin(made: Path) -> None:
    write_json(
        made / "plugins/tools/plugin.json", {"$schema": authoring.PLUGIN_SCHEMA, "name": "tools", "description": "Example MCP tools."}
    )
    add_mcp(made, {"time": {"type": "stdio", "command": "uvx", "args": ["mcp-server-time==2026.1.1"]}}, plugin="tools")
    assert authoring.build(made)[1] == []


def test_build_bakes_each_agents_plugins_at_one_commit(department, made, remote):
    tools_plugin(made)
    sha = publish(made, remote)
    configure_commons(department, remote, ["hello"], {"worker": ["tools"]})
    docker = Recorder()
    images.build(load(department), "v1", docker=docker, log=lambda _: None)

    manager_ctx, _, worker_ctx = docker.contexts[1:4]
    assert "commons/plugins/hello/skills/hello/SKILL.md" in manager_ctx
    assert not any(p.startswith("commons/plugins/tools/") for p in manager_ctx)
    assert "commons/plugins/tools/.mcp.json" in worker_ctx and "commons/plugins/hello/.claude-plugin/plugin.json" in worker_ctx
    assert worker_ctx["commons/commit"].strip() == sha
    dockerfile = worker_ctx["Dockerfile"]
    assert f'vdept.commons.commit="{sha}"' in dockerfile and 'vdept.commons.ref="stable"' in dockerfile
    assert f"ENV VD_COMMONS_DIR={images.COMMONS_DIR}" in dockerfile
    assert "RUN uvx --from mcp-server-time==2026.1.1 python -c pass" in dockerfile
    assert "uvx" not in manager_ctx["Dockerfile"]
    assert dockerfile.index("VD_COMMONS_DIR") < dockerfile.index("CMD ")


def test_moving_the_commons_tag_gives_a_new_version(department, made, remote):
    """A commons that follows a tag must change the image version when the tag moves (R10, R17)."""
    first = publish(made, remote)
    configure_commons(department, remote, ["hello"])
    (department / ".gitignore").write_text(".vdept/\n")
    commit_all(department)
    dept = load(department)
    before = images.version_for(dept)
    assert before == images.image_version(department, commons_commit=first)
    assert before.endswith(f"-c{first[: images.COMMONS_SHA_LEN]}")

    (made / "plugins" / "hello" / "README.md").write_text("A new release.\n")
    second = publish(made, remote)  # moves the stable tag
    after = images.version_for(dept)
    assert after != before and after.endswith(f"-c{second[: images.COMMONS_SHA_LEN]}")

    # A build names the commit it baked, without resolving the ref again; --version still wins.
    baked = images.BakedCommons(str(remote), "stable", "f" * 40, made)
    assert images.version_for(dept, baked=baked).endswith("-cffffffff")
    assert images.version_for(dept, "v9") == "v9"


def test_build_and_its_version_use_one_commons_commit(department, made, remote, monkeypatch):
    sha = publish(made, remote)
    configure_commons(department, remote, ["hello"])
    (department / ".gitignore").write_text(".vdept/\n")
    commit_all(department)
    seen = {}
    monkeypatch.setattr(images, "build", lambda dept, ver, reg, agents=None, **kw: seen.update(ver=ver, baked=kw["baked"]) or [])
    result = CliRunner().invoke(app, ["build", "-p", str(department)])
    assert result.exit_code == 0, result.output
    assert seen["baked"].commit == sha and seen["ver"].endswith(f"-c{sha[: images.COMMONS_SHA_LEN]}")


def test_build_without_a_commons_bakes_nothing(department):
    docker = Recorder()
    images.build(load(department), "v1", docker=docker, log=lambda _: None)
    assert not any(p.startswith("commons/") for p in docker.contexts[1])
    assert "VD_COMMONS_DIR" not in docker.contexts[1]["Dockerfile"]


def test_a_missing_plugin_stops_the_build(department, made, remote):
    publish(made, remote)
    configure_commons(department, remote, ["hello"], {"worker": ["tools"]})
    with pytest.raises(images.ImageError, match="agents/worker: the commons has no built plugin named tools"):
        images.build(load(department), "v1", docker=Recorder(), log=lambda _: None)


def test_uvx_packages_reads_both_forms(tmp_path):
    write_json(
        tmp_path / ".mcp.json",
        {
            "mcpServers": {
                "a": {"command": "uvx", "args": ["pkg-a==1.0"]},
                "b": {"command": "uvx", "args": ["--from", "pkg-b==2.0", "b-server", "--flag"]},
                "c": {"command": "npx", "args": ["-y", "pkg-c@1.0"]},
                "d": {"type": "http", "url": "https://example.com/mcp"},
            }
        },
    )
    assert images.uvx_packages(tmp_path) == ["pkg-a==1.0", "pkg-b==2.0"]


async def test_a_built_image_uses_its_baked_plugins_without_fetching(department, made, remote, tmp_path):
    from conftest import make_runtime

    publish(made, remote)
    configure_commons(department, remote, ["hello"])
    baked = tmp_path / "baked"
    shutil.copytree(made / "plugins/hello", baked / "plugins/hello")
    shutil.rmtree(remote)  # the commons repo is gone: only the baked copy can serve it
    rt, _ = make_runtime(department, {})
    rt.commons_dir = baked
    assert await rt.commons_plugins(rt.agents["worker"]) == [baked / "plugins/hello"]


def test_web_tools_are_opt_in(department):
    from vdept.harness.base import HarnessRequest
    from vdept.harness.claude import WEB_TOOLS, allowed_tools

    dept = load(department)

    def tools(agent):
        req = HarnessRequest(dept.agents[agent], "", "", department, "s", False, [], 1.0, 1.0)
        return allowed_tools(req, [])

    assert not set(WEB_TOOLS) & set(tools("worker"))
    soul = department / "agents" / "worker" / "soul.md"
    soul.write_text(soul.read_text().replace("\n---\n", "\nweb: true\n---\n", 1))
    dept = load(department)
    assert set(WEB_TOOLS) <= set(tools("worker"))
    assert not set(WEB_TOOLS) & set(tools("manager"))

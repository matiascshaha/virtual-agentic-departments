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
from conftest import edit_header, git
from typer.testing import CliRunner

from vdept.cli import app
from vdept.department.registry import REGISTRY_PATH, compile_registry, write_registry
from vdept.department.validate import validate
from vdept.deploy import images


class Recorder:
    """Stands in for docker: records each call, and what each build context held."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.contexts: list[dict[str, str]] = []
        self.folders: list[Path] = []

    def __call__(self, args: list[str], cwd: Path | None) -> None:
        self.calls.append(args)
        if args[0] == "build":
            self.folders.append(cwd)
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
    (department / "agents" / "worker.md").write_text("changed\n")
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
        ("worker", "demo-worker:abc123", "ghcr.io/me/demo-worker:abc123"),
    ]
    base_call, *agent_calls = docker.calls
    base = base_call[2]
    assert base.startswith("vdept-base:")
    base_ctx = docker.contexts[0]
    assert "vdept/cli.py" in base_ctx and "USER agent" in base_ctx["Dockerfile"]
    assert any(line.startswith("claude-agent-sdk==") for line in base_ctx["requirements.txt"].splitlines())
    assert f"uv=={images.UV_VERSION}" in base_ctx["requirements.txt"].splitlines()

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
    assert {"dept/project.yaml", "dept/agents/manager.md", "dept/agents/worker.md", f"dept/{REGISTRY_PATH}"} <= set(manager_ctx)


def test_the_base_image_pins_what_the_dependencies_need_too(monkeypatch):
    """Otherwise two builds of one version can differ. The image is Linux, wherever it is built."""
    needs = {
        "virtual-department": ["Web_Client[fast]>=1", "pytest; extra == 'dev'"],
        "web-client": ["core>=2", "speedups; extra == 'fast'", "docs-theme; extra == 'docs'", "pywin; sys_platform == 'win32'"],
        "core": [
            "web-client",
            "macs-only; platform_system == 'Darwin'",
            "linux-only; sys_platform == 'linux'",
            "old; python_version < '3.12'",
        ],
        "speedups": [],
        "linux-only": [],
    }

    def version(name: str) -> str:
        if name not in needs:
            raise images.importlib.metadata.PackageNotFoundError(name)
        return "1.0"

    monkeypatch.setattr(images.importlib.metadata, "requires", lambda name: needs[name])
    monkeypatch.setattr(images.importlib.metadata, "version", version)
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    assert images._pinned_requirements() == ["core==1.0", "linux-only==1.0", "speedups==1.0", "web-client==1.0"]
    del needs["linux-only"]  # as on a Mac
    assert images._pinned_requirements() == ["core==1.0", "speedups==1.0", "web-client==1.0"]


def test_the_base_tag_is_stable_for_the_same_library(department):
    dept = load(department)
    first, second = Recorder(), Recorder()
    images.build(dept, "v1", docker=first, log=lambda _: None)
    images.build(dept, "v2", docker=second, log=lambda _: None)
    assert first.calls[0] == second.calls[0]


def add_environment(root: Path, file: str, text: str) -> None:
    (root / "environments").mkdir(exist_ok=True)
    (root / "environments" / file).write_text(text)


PACKAGES = "packages:\n  apt: [graphviz]\n  npm: ['@scope/tool@1.2.3']\n  pip: ['httpie[socks]==3.2.4']\n"


def test_agents_that_share_an_environment_build_on_one_image(department):
    add_environment(department, "tools.yaml", PACKAGES)
    edit_header(department, "manager", "environment: tools")
    edit_header(department, "worker", "environment: tools")
    docker = Recorder()
    images.build(load(department), "v1", docker=docker, log=lambda _: None)
    base_call, environment_call, manager, worker = docker.calls
    tag = "vdept-environment/demo/tools:v1"
    assert environment_call == ["build", "--build-arg", f"BASE={base_call[2]}", "--tag", tag, "."]
    assert manager[2] == worker[2] == f"BASE={tag}"


def test_an_environments_packages_install_as_root_and_the_agent_does_not_run_as_root(department):
    add_environment(department, "tools.yaml", PACKAGES)
    edit_header(department, "worker", "environment: tools\nmcp_servers: {time: {command: uvx, args: [mcp-server-time==2026.11.4]}}")
    docker = Recorder()
    images.build(load(department), "v1", agents=["worker"], docker=docker, log=lambda _: None)
    _, environment, agent = (context["Dockerfile"] for context in docker.contexts)
    steps = [
        "USER root",
        "apt-get update",
        "apt-get install -y --no-install-recommends -o APT::Cmd::Pattern-Only=true graphviz",
        "/usr/local/bin/node /usr/local/bin/node",
        "/usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm",
        "npm-cli.js /usr/local/bin/npm",
        "npx-cli.js /usr/local/bin/npx",
        "npm install --global @scope/tool@1.2.3",
        "--constraint /opt/vdept/requirements.txt 'httpie[socks]==3.2.4' && pip check",
    ]
    places = [environment.index(step) for step in steps]
    assert places == sorted(places)
    order = ["FROM ${BASE}", "USER agent", "RUN uvx", "USER root\nCOPY dept/", "RUN chmod -R a+rX,go-w", "USER agent\nENV", "CMD"]
    assert [agent.index(step) for step in order] == sorted(agent.index(step) for step in order), "the agent cannot change its department"


def test_an_environment_installs_only_the_package_managers_it_lists(department):
    add_environment(department, "tools.yaml", "packages: {apt: [graphviz]}\n")
    edit_header(department, "worker", "environment: tools")
    docker = Recorder()
    images.build(load(department), "v1", agents=["worker"], docker=docker, log=lambda _: None)
    assert "npm" not in docker.contexts[1]["Dockerfile"] and "pip" not in docker.contexts[1]["Dockerfile"]


def test_an_environment_can_be_a_dockerfile(department):
    add_environment(department, "browser.Dockerfile", "ARG BASE\nFROM ${BASE}\nUSER root\nRUN true\n")
    edit_header(department, "worker", "environment: browser")
    docker = Recorder()
    images.build(load(department), "v1", agents=["worker"], docker=docker, log=lambda _: None)
    base_call, environment, check, agent = docker.calls
    tag = "vdept-environment/demo/browser:v1"
    file = str(department / "environments" / "browser.Dockerfile")
    assert environment == ["build", "--build-arg", f"BASE={base_call[2]}", "--tag", tag, "--file", file, "."]
    assert docker.folders[1] == department / "environments"
    assert check[0] == "run" and tag in check
    assert agent[2] == f"BASE={tag}"


def test_a_dockerfile_that_does_not_start_from_the_base_image_stops_the_build(department):
    add_environment(department, "browser.Dockerfile", "FROM python:3.12-slim\n")
    edit_header(department, "worker", "environment: browser")
    calls = []

    def docker(args, cwd):
        calls.append(args[0])
        if args[0] == "run":
            raise images.ImageError("failed")

    with pytest.raises(images.ImageError, match="environments/browser.Dockerfile must start from the base image"):
        images.build(load(department), "v1", agents=["worker"], docker=docker, log=lambda _: None)
    assert calls == ["build", "build", "run"]


def test_the_department_in_an_image_is_valid(department, tmp_path):
    """`vd run` validates the copy in the image, so it needs the environments its agents name."""
    add_environment(department, "tools.yaml", PACKAGES)
    add_environment(department, "browser.Dockerfile", "ARG BASE\nFROM ${BASE}\n")
    edit_header(department, "manager", "environment: browser")
    edit_header(department, "worker", "environment: tools")
    with images.agent_context(load(department), "worker", tmp_path) as ctx:
        assert validate(ctx / "dept")[1] == []


def test_a_changed_environment_marks_the_version_dirty(department):
    (department / ".gitignore").write_text(".vdept/\n")
    add_environment(department, "tools.yaml", PACKAGES)
    commit_all(department)
    assert "-dirty" not in images.image_version(department)
    add_environment(department, "tools.yaml", "packages: {pip: [ruff==0.14.8]}\n")
    assert "-dirty" in images.image_version(department)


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
    (department / "agents" / "worker.md").unlink()
    result = CliRunner().invoke(app, ["build", "-p", str(department), "--version", "v1"])
    assert result.exit_code == 1
    assert "error" in result.output


@pytest.mark.skipif(
    not os.environ.get("VD_DOCKER") or not shutil.which("docker"), reason="set VD_DOCKER=1 to build with a real Docker daemon"
)
def test_real_build(department):
    add_environment(department, "tools.yaml", "packages: {apt: [lua5.4], npm: [semver@7.7.2], pip: [httpie==3.2.4]}\n")
    edit_header(department, "worker", "environment: tools")
    images.build(load(department), "test", agents=["worker"], log=lambda _: None)
    script = "set -e; vd validate --path /dept; lua5.4 -v; semver 1.2.3; npx --version; http --version; id -un"
    out = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "demo-worker:test", "sh", "-c", script], capture_output=True, text=True, check=False
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert "OK: 2 agents" in out.stdout
    assert out.stdout.endswith("\nagent\n")


def test_an_image_starts_without_writing_to_its_department(department):
    load(department)
    folder = (department / REGISTRY_PATH).parent
    folder.chmod(0o555)
    try:
        result = CliRunner().invoke(app, ["validate", "-p", str(department)])
    finally:
        folder.chmod(0o755)
    assert result.exit_code == 0, result.output


# Each agent's own skills and MCP servers (R10)


SKILL = "---\ndescription: How we deploy.\n---\n\nDeploy it.\n"


def test_an_image_holds_only_its_own_agents_skills_and_servers(department):
    (department / "skills" / "deploy").mkdir(parents=True)
    (department / "skills" / "deploy" / "SKILL.md").write_text(SKILL)
    edit_header(department, "worker", "skills: [../skills/deploy]\nmcp_servers: {time: {command: uvx, args: [mcp-server-time==2026.11.4]}}")
    dept = load(department)
    docker = Recorder()
    images.build(dept, "v1", agents=["manager", "worker"], docker=docker, log=lambda _: None)
    _, manager_ctx, worker_ctx = docker.contexts
    assert worker_ctx["dept/.vdept/skills/worker/skills/deploy/SKILL.md"] == SKILL
    assert not any("skills" in path for path in manager_ctx)
    assert "RUN uvx --from mcp-server-time==2026.11.4 python -c pass" in worker_ctx["Dockerfile"]
    assert "uvx" not in manager_ctx["Dockerfile"]


def test_a_changed_lock_file_marks_the_version_dirty(department):
    (department / ".gitignore").write_text(".vdept/\n")
    commit_all(department)
    assert "-dirty" not in images.image_version(department)
    (department / "vd.lock").write_text("{}\n")
    assert "-dirty" in images.image_version(department)


def test_web_tools_are_opt_in(department):
    from vdept.harness.base import HarnessRequest
    from vdept.harness.claude import WEB_TOOLS, allowed_tools

    dept = load(department)

    def tools(agent):
        req = HarnessRequest(dept.agents[agent], "", "", department, "s", False, [], 1.0, 1.0)
        return allowed_tools(req)

    assert not set(WEB_TOOLS) & set(tools("worker"))
    agent_file = department / "agents" / "worker.md"
    agent_file.write_text(agent_file.read_text().replace("\n---\n", "\nweb: true\n---\n", 1))
    dept = load(department)
    assert set(WEB_TOOLS) <= set(tools("worker"))
    assert not set(WEB_TOOLS) & set(tools("manager"))

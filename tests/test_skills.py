"""An agent's skills and MCP servers (R10): where skills come from, the lock file, and what reaches Claude Code."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from conftest import edit_header, git, make_bare_repo
from typer.testing import CliRunner

from vdept.cli import app
from vdept.department import skills
from vdept.department.config import AgentSpec, load_agent
from vdept.department.mcp_servers import McpServer
from vdept.department.skills import SkillError, gather, skills_of
from vdept.harness.base import HarnessRequest
from vdept.harness.claude import ClaudeHarness

LINK = "https://github.com/acme/skills/tree/main/tools/pdf"


@pytest.fixture
def acme(tmp_path: Path, monkeypatch) -> Path:
    """A repo of skills that git finds at github.com/acme/skills."""
    bare = make_bare_repo(tmp_path, "acme", {"tools/pdf/SKILL.md": "Version 1\n", "tools/pdf/fill.py": "fill\n"})
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{bare}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/acme/skills.git")
    monkeypatch.setattr(skills, "CACHE", tmp_path / "cache")
    return bare


def change(acme: Path, files: dict[str, str], branch: str = "main") -> str:
    seed = acme.parent.parent / "seed" / "acme"
    git(seed, "checkout", "-q", "-B", branch)
    for name, text in files.items():
        (seed / name).parent.mkdir(parents=True, exist_ok=True)
        (seed / name).write_text(text)
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=a", "-c", "user.email=a@x", "commit", "-q", "-m", "change")
    git(seed, "push", "-q", str(acme), branch)
    return git(seed, "rev-parse", "HEAD").strip()


def agents(department: Path, *listed: str) -> dict[str, AgentSpec]:
    spec = load_agent(department / "agents" / "worker.md")
    spec.header.skills = list(listed)
    return {"worker": spec}


def text(department: Path, skill: str = "pdf") -> str:
    return (skills_of(department, "worker") / "skills" / skill / "SKILL.md").read_text()


async def test_a_linked_skill_stays_at_its_commit_until_an_upgrade(department, acme):
    listed = agents(department, LINK)
    first = git(acme, "rev-parse", "main").strip()
    assert await gather(department, listed) == {LINK: first}
    assert text(department) == "Version 1\n" and (skills_of(department, "worker") / "skills/pdf/fill.py").is_file()

    second = change(acme, {"tools/pdf/SKILL.md": "Version 2\n"})
    assert await gather(department, listed) == {}
    assert text(department) == "Version 1\n"
    assert await gather(department, listed, upgrade=True) == {LINK: second}
    assert text(department) == "Version 2\n"
    assert yaml.safe_load((department / "vd.lock").read_text()) == {LINK: {"commit": second, "path": "tools/pdf"}}


async def test_locked_skills_need_no_network(department, acme, monkeypatch):
    await gather(department, agents(department, LINK))
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "nothing-here")
    monkeypatch.setattr(skills, "run", None)
    assert await gather(department, agents(department, LINK)) == {}
    assert text(department) == "Version 1\n"


async def test_a_link_can_name_a_branch_with_slashes_a_tag_or_a_commit(department, acme):
    commit = change(acme, {"tools/pdf/SKILL.md": "On a branch\n"}, "fix/pdf")
    git(acme, "-c", "user.name=a", "-c", "user.email=a@x", "tag", "-a", "v1", "-m", "v1", commit)
    for ref in ("fix/pdf", "v1", commit):
        link = f"https://github.com/acme/skills/tree/{ref}/tools/pdf"
        assert await gather(department, agents(department, link)) == {link: commit}
        assert text(department) == "On a branch\n"


async def test_a_skill_can_be_a_folder_in_the_department(department):
    (department / "skills/deploy").mkdir(parents=True)
    (department / "skills/deploy/SKILL.md").write_text("Deploy it.\n")
    assert await gather(department, agents(department, "../skills/deploy")) == {}
    assert text(department, "deploy") == "Deploy it.\n"
    assert not (department / "vd.lock").exists()
    await gather(department, agents(department))
    assert skills_of(department, "worker") is None


async def test_a_skill_that_cannot_be_used_is_an_error(department, acme, tmp_path):
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "SKILL.md").write_text("secret\n")
    (department / "skills/sneaky").mkdir(parents=True)
    (department / "skills/sneaky/SKILL.md").write_text("x\n")
    (department / "skills/sneaky/keys").symlink_to(tmp_path / "private")
    (department / "skills/pdf").mkdir()
    (department / "skills/pdf/SKILL.md").write_text("x\n")
    for listed, problem in {
        ("deploy",): "has no SKILL.md",
        ("https://github.com/acme/skills",): "is not a link to a folder",
        ("https://github.com/acme/skills/tree/nope/tools/pdf",): "names no branch or tag",
        ("https://github.com/acme/skills/tree/main/tools/none",): "has no SKILL.md",
        ("https://github.com/acme/skills/tree/main/../../x",): "leads out of its repo",
        ("../../private",): "leads out of its repo",
        ("../skills/sneaky",): "symbolic links",
        (LINK, "../skills/pdf"): "two skills are named 'pdf'",
    }.items():
        with pytest.raises(SkillError, match=f"agents/worker.md: .*{problem}"):
            await gather(department, agents(department, *listed))
    assert not (department / "vd.lock").exists()


def test_validate_locks_links_and_says_so(department, acme):
    edit_header(department, "worker", f"skills: ['{LINK}']")
    result = CliRunner().invoke(app, ["validate", "-p", str(department)])
    assert result.exit_code == 0 and f"Locked {LINK}" in result.output and "Commit vd.lock" in result.output
    assert "Locked" not in CliRunner().invoke(app, ["validate", "-p", str(department)]).output


@pytest.mark.parametrize(
    ("server", "problem"),
    [
        ("{command: uvx, args: [some-mcp]}", "pin the Python package"),
        ("{command: npx, args: [-y, some-mcp@latest]}", "pin the npm package"),
        ("{command: server, env: {API_KEY: hunter2}}", "API_KEY looks like a secret"),
        ("{url: 'https://x.com', headers: {Authorization: Bearer abc}}", "Authorization looks like a secret"),
        ("{command: server, args: [ghp_abcdefghijklmnopqrstuvwx]}", "looks like a secret"),
        ("{command: server, url: 'https://x.com'}", "either a command or a url"),
        ("{}", "either a command or a url"),
        ("{url: 'https://x.com', args: [a]}", "args and env go with a command"),
        ("{url: x.com}", "url must start with"),
    ],
)
def test_mcp_server_rules(department, server, problem):
    edit_header(department, "worker", f"mcp_servers: {{s: {server}}}")
    result = CliRunner().invoke(app, ["validate", "-p", str(department)])
    assert result.exit_code == 1 and problem in result.output


def test_an_mcp_server_cannot_take_the_departments_name(department):
    edit_header(department, "worker", "mcp_servers: {vdept: {command: server}}")
    result = CliRunner().invoke(app, ["validate", "-p", str(department)])
    assert result.exit_code == 1 and "'vdept'" in result.output


def test_mcp_server_package_and_variables():
    assert McpServer(command="uvx", args=["pkg-a==1.0"]).python_package == "pkg-a==1.0"
    assert McpServer(command="uvx", args=["--from", "pkg-b@2.0", "b-server", "--flag"]).python_package == "pkg-b==2.0"
    assert McpServer(command="npx", args=["-y", "pkg-c@1.0.0"]).python_package is None
    remote = McpServer(url="https://x.com/${TENANT}", headers={"Authorization": "Bearer ${TOKEN}"})
    assert remote.variables == {"TENANT", "TOKEN"}


async def test_claude_code_gets_the_agents_skills_and_servers(department, monkeypatch):
    (department / "skills/deploy").mkdir(parents=True)
    (department / "skills/deploy/SKILL.md").write_text("Deploy it.\n")
    edit_header(department, "worker", "mcp_servers: {tickets: {url: 'https://x.com', headers: {Authorization: '${TOKEN}'}}}")
    await gather(department, agents(department, "../skills/deploy"))
    seen = []

    async def fake(prompt, options, timeout_s):
        seen.append(options)
        return "stopped"

    monkeypatch.setattr("vdept.harness.claude._last_result", fake)
    agent = load_agent(department / "agents/worker.md")
    for folder in (skills_of(department, "worker"), None):
        await ClaudeHarness(None).run(HarnessRequest(agent, "", "", department, "s", False, [], 1.0, 1.0, skills=folder))
    with_skills, without = seen
    assert with_skills.plugins == [{"type": "local", "path": str(department / ".vdept/skills/worker")}]
    assert with_skills.skills == ["worker:deploy"]
    assert with_skills.mcp_servers["tickets"] == {"type": "http", "url": "https://x.com", "headers": {"Authorization": "${TOKEN}"}}
    assert "mcp__tickets" in with_skills.allowed_tools
    assert without.plugins == [] and without.skills is None


def test_run_stops_when_a_servers_variable_is_not_set(department, nats_url, monkeypatch):
    monkeypatch.delenv("TICKETS_TOKEN", raising=False)
    edit_header(department, "worker", "mcp_servers: {tickets: {url: 'https://x.com', headers: {Authorization: '${TICKETS_TOKEN}'}}}")
    result = CliRunner().invoke(app, ["run", "-p", str(department), "--nats", nats_url, "--role", "worker"])
    assert result.exit_code == 1 and "the MCP server tickets needs TICKETS_TOKEN in the environment" in result.output

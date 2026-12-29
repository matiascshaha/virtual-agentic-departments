"""An agent's skills and MCP servers (R10): where skills come from, the lock file, and what reaches Claude Code."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
import yaml
from claude_agent_sdk import ClaudeAgentOptions
from conftest import edit_header, git, make_bare_repo
from typer.testing import CliRunner

from vdept.cli import app
from vdept.department import skills
from vdept.department.config import AgentSpec, load_agent
from vdept.department.mcp_servers import McpServer
from vdept.department.skills import SkillError, gather
from vdept.department.validate import validate
from vdept.deploy import images
from vdept.harness.base import HarnessRequest
from vdept.harness.claude import ClaudeHarness, _Ended


def skill(text: str) -> str:
    return f"---\ndescription: For tests.\n---\n\n{text}\n"


LINK = "https://github.com/acme/skills/tree/main/tools/pdf"
FROM_GIT = f"git+https://github.com/acme/tools@{'0123abcd' * 5}#subdirectory=server"


@pytest.fixture
def acme(tmp_path: Path, monkeypatch) -> Path:
    """A repo of skills that git finds at github.com/acme/skills."""
    bare = make_bare_repo(tmp_path, "acme", {"tools/pdf/SKILL.md": skill("Version 1"), "tools/pdf/fill.py": "fill\n"})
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


async def gathered(department: Path, *listed: str, upgrade: bool = False) -> tuple[dict[str, str], dict[str, str]]:
    """Gather a worker's skills: the links that changed, and each skill's text by name."""
    with tempfile.TemporaryDirectory() as tmp:
        changed = await gather(department, agents(department, *listed), Path(tmp), upgrade=upgrade)
        return changed, {file.parent.name: file.read_text() for file in Path(tmp).glob("worker/skills/*/SKILL.md")}


async def test_a_linked_skill_stays_at_its_commit_until_an_upgrade(department, acme):
    first = git(acme, "rev-parse", "main").strip()
    assert await gathered(department, LINK) == ({LINK: first}, {"pdf": skill("Version 1")})

    second = change(acme, {"tools/pdf/SKILL.md": skill("Version 2")})
    assert await gathered(department, LINK) == ({}, {"pdf": skill("Version 1")})
    assert await gathered(department, LINK, upgrade=True) == ({LINK: second}, {"pdf": skill("Version 2")})
    assert yaml.safe_load((department / "vd.lock").read_text()) == {LINK: {"commit": second, "path": "tools/pdf"}}


async def test_a_link_nobody_uses_leaves_the_lock_file(department, acme):
    await gathered(department, LINK)
    assert await gathered(department) == ({}, {})
    assert not (department / "vd.lock").exists()


async def test_locked_skills_need_no_network(department, acme, monkeypatch):
    await gathered(department, LINK)
    monkeypatch.setattr(skills, "run", None)
    assert await gathered(department, LINK) == ({}, {"pdf": skill("Version 1")})


async def test_a_link_can_name_a_branch_with_slashes_a_tag_or_a_commit(department, acme):
    commit = change(acme, {"tools/pdf/SKILL.md": skill("On a branch")}, "fix/pdf")
    git(acme, "-c", "user.name=a", "-c", "user.email=a@x", "tag", "-a", "v1", "-m", "v1", commit)
    for ref in ("fix/pdf", "v1", commit):
        link = f"https://github.com/acme/skills/tree/{ref}/tools/pdf"
        assert await gathered(department, link) == ({link: commit}, {"pdf": skill("On a branch")})


async def test_a_linked_folder_can_have_a_space_in_its_name(department, acme):
    change(acme, {"my tools/csv/SKILL.md": skill("csv")})
    assert (await gathered(department, "https://github.com/acme/skills/tree/main/my%20tools/csv"))[1] == {"csv": skill("csv")}


async def test_a_repo_can_be_one_skill(department, acme):
    change(acme, {"SKILL.md": skill("The whole repo")})
    assert (await gathered(department, "https://github.com/acme/skills/tree/main"))[1] == {"skills": skill("The whole repo")}


async def test_a_skill_can_be_a_folder_in_the_department(department):
    (department / "skills/deploy").mkdir(parents=True)
    (department / "skills/deploy/SKILL.md").write_text(skill("Deploy it."))
    (department / "skills/deploy/.env").write_text("KEY=1\n")
    await gather(department, agents(department, "../skills/deploy"), department / "out")
    assert [file.name for file in (department / "out/worker/skills/deploy").iterdir()] == ["SKILL.md"]
    assert not (department / "vd.lock").exists()


async def test_a_skill_that_cannot_be_used_is_an_error(department, acme, tmp_path):
    for folder in (tmp_path / "private", department / "know-how", department / "skills/sneaky", department / "skills/pdf"):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(skill("x"))
    (department / "skills/sneaky/keys").symlink_to(tmp_path / "private")
    for name, text in {
        "plain": "No header.\n",
        "colon": "---\ndescription: Use when: testing\n---\n",
        "unnamed": "---\nname: unnamed\n---\n",
        "odd, name": skill("x"),
    }.items():
        (department / "skills" / name).mkdir()
        (department / "skills" / name / "SKILL.md").write_text(text)
    for listed, problem in {
        ("deploy",): "outside the department's skills/ folder",
        ("../know-how",): "outside the department's skills/ folder",
        ("../../private",): "outside the department's skills/ folder",
        ("../skills/none",): "has no SKILL.md",
        ("../skills/plain",): "'plain' cannot be read",
        ("../skills/colon",): "'colon' cannot be read. A text with a colon in its header needs quotes",
        ("../skills/unnamed",): "'unnamed' needs a description",
        ("../skills/odd, name",): "must be named with letters",
        ("../skills/sneaky",): "symbolic links",
        ("https://github.com/acme/skills",): "is not a link to a folder",
        ("https://github.com/acme/skills/tree/nope/tools/pdf",): "does not start with a branch or tag",
        ("https://github.com/acme/skills/tree/main/tools/none",): "has no SKILL.md",
        ("https://github.com/acme/skills/tree/main/tools",): "has no SKILL.md",
        ("https://github.com/acme/skills/tree/main/../../x",): "or the linked repo",
        (LINK, "../skills/pdf"): "two skills are named 'pdf'",
    }.items():
        with pytest.raises(SkillError, match=f"agents/worker.md: .*{problem}"):
            await gathered(department, *listed)
    assert not (department / "vd.lock").exists()


@pytest.mark.parametrize("commit", ["main", "../../../private", "--upload-pack=x"])
async def test_the_lock_file_holds_only_commits(department, acme, commit):
    (department / "vd.lock").write_text(yaml.safe_dump({LINK: {"commit": commit, "path": "tools/pdf"}}))
    with pytest.raises(SkillError, match="vd.lock cannot be read"):
        await gathered(department, LINK)


async def test_fetching_a_skill_from_a_git_hook_leaves_the_callers_repo_alone(department, acme, monkeypatch):
    git(department, "init", "-q", "-b", "main")
    monkeypatch.setenv("GIT_DIR", str(department / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(department / ".git/index"))
    assert (await gathered(department, LINK))[1] == {"pdf": skill("Version 1")}
    assert (department / ".git/HEAD").read_text() == "ref: refs/heads/main\n"
    assert not (department / ".git/index").exists()


def test_building_one_agent_keeps_the_other_agents_links(department, acme):
    change(acme, {"tools/csv/SKILL.md": skill("csv")})
    edit_header(department, "worker", f"skills: ['{LINK}']")
    edit_header(department, "manager", "skills: ['https://github.com/acme/skills/tree/main/tools/csv']")
    CliRunner().invoke(app, ["validate", "-p", str(department)])
    locked = (department / "vd.lock").read_text()
    dept, _ = validate(department)
    images.build(dept, "v1", agents=["worker"], docker=lambda args, cwd: None, log=lambda _: None)
    assert locked.count("commit:") == 2 and (department / "vd.lock").read_text() == locked


def test_validate_locks_links_and_says_so(department, acme):
    edit_header(department, "worker", f"skills: ['{LINK}']")
    result = CliRunner().invoke(app, ["validate", "-p", str(department)])
    assert result.exit_code == 0 and f"Locked {LINK}" in result.output and "Commit vd.lock" in result.output
    change(acme, {"tools/pdf/SKILL.md": skill("Version 2")})
    assert "Locked" not in CliRunner().invoke(app, ["validate", "-p", str(department)]).output
    assert f"Locked {LINK}" in CliRunner().invoke(app, ["upgrade", "-p", str(department)]).output


@pytest.mark.parametrize(
    ("server", "problem"),
    [
        ("{command: uvx, args: [some-mcp]}", "pin 'some-mcp' to an exact version"),
        ("{command: /usr/bin/uvx, args: [some-mcp]}", "pin 'some-mcp' to an exact version"),
        ("{command: uvx, args: [--from=other, some-mcp==1.0]}", "pin 'other' to an exact version"),
        ("{command: uvx, args: [--with, other, some-mcp==1.0]}", "pin 'other' to an exact version"),
        ("{command: uvx, args: [--with, other@1.0, some-mcp==1.0]}", "pin 'other@1.0' to an exact version"),
        ("{command: uvx, args: [--with, 'other,some-mcp==1.0', some-mcp==1.0]}", "pin 'other,some-mcp==1.0'"),
        ("{command: uvx, args: [--with-requirements, x.txt, some-mcp==1.0]}", "--with-requirements is not supported"),
        ("{command: uvx, args: [--from, 'git+https://github.com/acme/tools@main', some-mcp]}", "to an exact version"),
        ("{command: uvx, args: [--from, 'git+https://github.com/acme/tools@0123abc', some-mcp]}", "to an exact version"),
        (f"{{command: uvx, args: ['{FROM_GIT}']}}", "to an exact version"),
        (f"{{command: uvx, args: [--with, '{FROM_GIT}', some-mcp==1.0]}}", "to an exact version"),
        ("{command: uvx}", "name the package to run"),
        ("{command: npx, args: [-y, some-mcp@latest]}", "pin 'some-mcp@latest' to an exact version"),
        ("{command: npx, args: [-p, a@1.0.0, -p, b, b]}", "pin 'b' to an exact version"),
        ("{command: uv, args: [tool, run, some-mcp]}", "uvx or npx instead of uv"),
        ("{command: uvx, args: [ghp_abcdefghijklmnopqrstuvwx]}", "an argument or the url looks like a secret"),
        ("{command: server, env: {DATABASE_URL: 'postgres://me:hunter2@db/x'}}", "DATABASE_URL looks like a secret"),
        ("{url: 'https://x.com', headers: {Authorization: 'Bearer hunter2 ${X}'}}", "Authorization looks like a secret"),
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
    assert "ghp_" not in result.output and "hunter2" not in result.output


@pytest.mark.parametrize(
    "server",
    [
        "{command: uvx, args: [--from=some-mcp==1.2.3, some-mcp, --from, anything]}",
        f"{{command: uvx, args: [--from, '{FROM_GIT}', some-mcp]}}",
        "{command: uvx, args: [--default-index, 'https://x.com/simple', 'some-mcp[extra]==1.0']}",
        "{command: npx, args: [-y, --package=@acme/some-mcp@1.2.3, some-mcp]}",
        "{command: server, env: {MAX_TOKENS: '4096', TOKEN_URL: 'https://x.com', DATABASE_URL: 'postgres://me:${PW}@db/x'}}",
        "{url: 'https://x.com', headers: {Authorization: 'Bearer ${TOKEN}', X-Api-Key: '${KEY}'}}",
    ],
)
def test_mcp_servers_that_are_fine(department, server):
    edit_header(department, "worker", f"mcp_servers: {{s: {server}}}")
    result = CliRunner().invoke(app, ["validate", "-p", str(department)])
    assert result.exit_code == 0, result.output


def test_an_mcp_server_cannot_take_the_departments_name(department):
    edit_header(department, "worker", "mcp_servers: {vdept: {command: server}}")
    result = CliRunner().invoke(app, ["validate", "-p", str(department)])
    assert result.exit_code == 1 and "'vdept'" in result.output


def test_what_an_image_installs_for_a_server():
    assert McpServer(command="uvx", args=["pkg-a==1.0", "--flag"]).uvx_options == ["--from", "pkg-a==1.0"]
    assert McpServer(command="uvx", args=["--python=3.12", "pkg-b@2.0"]).uvx_options == ["--python", "3.12", "--from", "pkg-b==2.0"]
    named = McpServer(command="uvx", args=["--with", "extra==1", "--from", "pkg-c==1.0", "c-server"])
    assert named.uvx_options == ["--with", "extra==1", "--from", "pkg-c==1.0"]
    assert McpServer(command="uvx", args=["--from", FROM_GIT, "some-mcp"]).uvx_options == ["--from", FROM_GIT]
    assert McpServer(command="npx", args=["-y", "pkg-d@1.0.0"]).uvx_options is None


def test_the_variables_a_server_needs():
    remote = McpServer(url="https://x.com/${TENANT}", headers={"Authorization": "Bearer ${TOKEN}"})
    assert remote.variables == {"TENANT", "TOKEN"}
    assert McpServer(command="${HOME}/server", args=["${A}"], env={"B": "${C}"}).variables == {"HOME", "A", "C"}


async def options_for(request: HarnessRequest, monkeypatch) -> ClaudeAgentOptions:
    """The options the harness starts Claude Code with."""
    seen = []

    async def fake(prompt, options, timeout_s):
        seen.append(options)
        return _Ended(None, "stopped")

    monkeypatch.setattr("vdept.harness.claude._until_the_end", fake)
    await ClaudeHarness().run(request)
    return seen[0]


async def test_claude_code_gets_the_agents_skills_and_servers(department, monkeypatch):
    (department / "skills/deploy").mkdir(parents=True)
    (department / "skills/deploy/SKILL.md").write_text(skill("Deploy it."))
    edit_header(department, "worker", "mcp_servers: {tickets: {url: 'https://x.com', headers: {Authorization: '${TOKEN}'}}}")
    await gather(department, agents(department, "../skills/deploy"), department / "out")
    request = HarnessRequest(load_agent(department / "agents/worker.md"), "", "", department, "s", False, [], 1.0, 1.0)

    without = await options_for(request, monkeypatch)
    assert without.plugins == [] and without.skills == []
    request.skills = department / "out/worker"
    options = await options_for(request, monkeypatch)
    assert options.plugins == [{"type": "local", "path": str(department / "out/worker")}]
    assert options.skills == ["worker:deploy"]
    assert options.mcp_servers["tickets"] == {"type": "http", "url": "https://x.com", "headers": {"Authorization": "${TOKEN}"}}
    assert "mcp__tickets" in options.allowed_tools


async def test_a_uvx_server_runs_offline_only_in_an_image(department, monkeypatch):
    edit_header(department, "worker", "mcp_servers: {time: {command: uvx, args: [mcp-server-time==2026.11.4]}}")
    request = HarnessRequest(load_agent(department / "agents/worker.md"), "", "", department, "s", False, [], 1.0, 1.0)
    assert (await options_for(request, monkeypatch)).mcp_servers["time"]["env"] == {}
    monkeypatch.setenv("VD_AGENT", "worker")
    assert (await options_for(request, monkeypatch)).mcp_servers["time"]["env"] == {"UV_OFFLINE": "1"}


def test_run_stops_when_a_servers_variable_is_not_set(department, nats_url, database, monkeypatch):
    monkeypatch.delenv("TICKETS_TOKEN", raising=False)
    edit_header(department, "worker", "mcp_servers: {tickets: {url: 'https://x.com', headers: {Authorization: '${TICKETS_TOKEN}'}}}")
    result = CliRunner().invoke(app, ["run", "-p", str(department), "--nats", nats_url, "--database", database, "--role", "worker"])
    assert result.exit_code == 1 and "the MCP server tickets needs TICKETS_TOKEN in the environment" in result.output


@pytest.mark.parametrize("in_image", [False, True])
def test_run_gives_the_agents_their_skills(department, nats_url, database, monkeypatch, in_image):
    (department / "skills/deploy").mkdir(parents=True)
    (department / "skills/deploy/SKILL.md").write_text(skill("From the department"))
    built = department / ".vdept/skills/worker/skills/deploy"
    built.mkdir(parents=True)
    (built / "SKILL.md").write_text(skill("From the image"))
    edit_header(department, "worker", "skills: [../skills/deploy]")
    found = []

    def start(rt, stop, roles, copies):
        found.append((rt.skills_of("worker") / "skills/deploy/SKILL.md").read_text())
        stop.set()
        return []

    monkeypatch.setattr("vdept.runtime.department.start", start)
    if in_image:
        monkeypatch.setenv("VD_AGENT", "worker")
    result = CliRunner().invoke(app, ["run", "-p", str(department), "--nats", nats_url, "--database", database])
    assert result.exit_code == 0, result.output
    assert found == [skill("From the image" if in_image else "From the department")]

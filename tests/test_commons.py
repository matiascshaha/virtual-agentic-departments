"""The commons (R10): the Agent Plugins format, our rules, Claude Code's generated files, and fetching."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import git, make_runtime
from typer.testing import CliRunner

from vdept import commons
from vdept.adapters.cli import is_final, outbox, send_request
from vdept.cli import app
from vdept.department import start


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def add_mcp(root: Path, servers: dict, plugin: str = "core") -> None:
    write_json(root / "plugins" / plugin / "mcp.json", {"$schema": commons.MCP_SCHEMA, "mcpServers": servers})


@pytest.fixture
def made(tmp_path: Path) -> Path:
    root = tmp_path / "agent-commons"
    root.mkdir()
    commons.init(root, "agent-commons", "Matias")
    return root


def messages(problems) -> str:
    return "\n".join(str(p) for p in problems)


def test_init_builds_a_valid_commons(made: Path):
    assert commons.check(made) == []
    market = json.loads((made / ".claude-plugin/marketplace.json").read_text())
    assert market["name"] == "agent-commons" and market["owner"] == {"name": "Matias"}
    assert market["plugins"] == [{"name": "core", "source": "./plugins/core", "description": "Skills and MCP servers every agent gets."}]
    claude = json.loads((made / "plugins/core/.claude-plugin/plugin.json").read_text())
    assert claude == {"name": "core", "version": "0.1.0", "description": "Skills and MCP servers every agent gets."}
    assert json.loads((made / "plugins/core/.mcp.json").read_text()) == {"mcpServers": {}}


def test_claude_mcp_translation(made: Path):
    add_mcp(
        made,
        {
            "local": {"type": "stdio", "command": "./bin/server", "args": ["--data", "${PLUGIN_DATA}/db"], "env": {"MODE": "fast"}},
            "pinned": {"type": "stdio", "command": "uvx", "args": ["mcp-server-fetch==2025.4.7"], "cwd": "./work"},
            "remote": {"type": "streamable-http", "url": "https://mcp.example.com/mcp", "headers": {"X-Tenant": "acme"}},
            "legacy": {"type": "sse", "url": "http://localhost:8080/sse"},
        },
    )
    changed, problems = commons.build(made)
    assert problems == [] and changed == ["plugins/core/.mcp.json"]
    servers = json.loads((made / "plugins/core/.mcp.json").read_text())["mcpServers"]
    root_env = {"PLUGIN_ROOT": "${CLAUDE_PLUGIN_ROOT}", "PLUGIN_DATA": "${CLAUDE_PLUGIN_DATA}"}
    assert servers["local"] == {
        "type": "stdio",
        "command": "${CLAUDE_PLUGIN_ROOT}/bin/server",
        "args": ["--data", "${CLAUDE_PLUGIN_DATA}/db"],
        "cwd": "${CLAUDE_PLUGIN_ROOT}",
        "env": {"MODE": "fast", **root_env},
    }
    assert servers["pinned"]["command"] == "uvx" and servers["pinned"]["cwd"] == "${CLAUDE_PLUGIN_ROOT}/work"
    assert servers["remote"] == {"type": "http", "url": "https://mcp.example.com/mcp", "headers": {"X-Tenant": "acme"}}
    assert servers["legacy"] == {"type": "sse", "url": "http://localhost:8080/sse"}
    assert commons.check(made) == []


def test_check_finds_stale_generated_files(made: Path):
    manifest = json.loads((made / "plugins/core/plugin.json").read_text())
    write_json(made / "plugins/core/plugin.json", {**manifest, "version": "0.2.0"})
    assert "plugins/core/.claude-plugin/plugin.json: out of date" in messages(commons.check(made))
    commons.build(made)
    assert commons.check(made) == []


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        ({"type": "stdio", "command": "npx", "args": ["-y", "some-mcp"]}, "pin the npm package"),
        ({"type": "stdio", "command": "npx", "args": ["-y", "some-mcp@latest"]}, "pin the npm package"),
        ({"type": "stdio", "command": "npx", "args": ["-y", "@scope/some-mcp@^1.2.0"]}, "pin the npm package"),
        ({"type": "stdio", "command": "uvx", "args": ["some-mcp"]}, "pin the Python package"),
        ({"type": "stdio", "command": "uvx", "args": ["--from", "some-mcp>=1", "some-mcp"]}, "pin the Python package"),
        ({"type": "stdio", "command": "docker", "args": ["run", "-i", "ghcr.io/x/mcp:latest"]}, "by digest"),
        ({"type": "stdio", "command": "node server.js"}, "one executable"),
        ({"type": "stdio", "command": "bin/server"}, "start with ./"),
        ({"type": "stdio", "command": "./s", "env": {"GITHUB_TOKEN": "ghp_abcdefghijklmnopqrstuvwx"}}, "looks like a secret"),
        ({"type": "stdio", "command": "./s", "env": {"API_KEY": "hunter2"}}, "looks like a secret"),
        ({"type": "stdio", "command": "./s", "env": {"TOKEN": "${GITHUB_TOKEN}"}}, "only ${PLUGIN_ROOT} and ${PLUGIN_DATA}"),
        ({"type": "stdio", "command": "./s", "env": {"PLUGIN_ROOT": "/x"}}, "must not set PLUGIN_ROOT"),
        ({"type": "stdio", "command": "./s", "cwd": "../outside"}, "cwd must start with"),
        ({"type": "stdio", "command": "./s", "url": "https://x"}, "fields not allowed"),
        ({"type": "streamable-http", "url": "http://mcp.example.com"}, "must use https"),
        ({"type": "streamable-http", "url": "https://x.com", "headers": {"Authorization": "Bearer abc"}}, "looks like a secret"),
        ({"type": "websocket", "url": "wss://x"}, "type must be"),
    ],
)
def test_mcp_rules(made: Path, server: dict, expected: str):
    add_mcp(made, {"s": server})
    assert expected in messages(commons.check(made))


@pytest.mark.parametrize(
    "server",
    [
        {"type": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-everything@2025.7.1"]},
        {"type": "stdio", "command": "uvx", "args": ["mcp-server-fetch==2025.4.7"]},
        {"type": "stdio", "command": "uvx", "args": ["--from", "some-mcp==1.2.3", "some-mcp-server"]},
        {"type": "stdio", "command": "docker", "args": ["run", "-i", "--rm", "ghcr.io/x/mcp@sha256:" + "a" * 64]},
        {"type": "stdio", "command": "python3", "args": ["./server.py"], "env": {"LOG_LEVEL": "info"}},
    ],
)
def test_pinned_servers_pass(made: Path, server: dict):
    add_mcp(made, {"s": server})
    commons.build(made)
    assert commons.check(made) == []


def test_manifest_and_skill_rules(made: Path):
    write_json(made / "plugins/Bad_Name/plugin.json", {"$schema": commons.PLUGIN_SCHEMA, "name": "Bad_Name", "description": "x"})
    write_json(
        made / "plugins/other/plugin.json",
        {"$schema": "https://example.com/x", "name": "wrong", "colour": "red", "author": {"handle": "x"}},
    )
    skill = made / "plugins/core/skills/mismatch/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: something-else\n---\nDo it.\n")
    (made / "plugins/core/skills/empty").mkdir()
    text = messages(commons.check(made))
    assert "plugins/Bad_Name/plugin.json: name must be" in text
    assert "plugins/other/plugin.json: $schema must be" in text
    assert "name 'wrong' must match its folder 'other'" in text
    assert "fields the standard does not allow: colour" in text
    assert "author may hold only" in text
    assert "plugins/other/plugin.json: add a description" in text
    assert "skills/mismatch/SKILL.md: name 'something-else' must match its folder" in text
    assert "skills/mismatch/SKILL.md: description is required" in text
    assert "skills/empty/SKILL.md: not found" in text


def test_build_writes_nothing_when_the_commons_is_broken(made: Path):
    add_mcp(made, {"s": {"type": "stdio", "command": "npx", "args": ["some-mcp"]}})
    before = (made / "plugins/core/.mcp.json").read_text()
    changed, problems = commons.build(made)
    assert changed == [] and problems
    assert (made / "plugins/core/.mcp.json").read_text() == before


def test_cli_commands(tmp_path: Path):
    runner = CliRunner()
    target = tmp_path / "team-commons"
    result = runner.invoke(app, ["commons", "init", str(target), "--owner", "Team"])
    assert result.exit_code == 0, result.output
    assert runner.invoke(app, ["commons", "check", "-p", str(target)]).exit_code == 0
    add_mcp(target, {"s": {"type": "stdio", "command": "uvx", "args": ["mcp-server-fetch==2025.4.7"]}})
    failed = runner.invoke(app, ["commons", "check", "-p", str(target)])
    assert failed.exit_code == 1 and "out of date" in failed.output
    built = runner.invoke(app, ["commons", "build", "-p", str(target)])
    assert built.exit_code == 0 and "plugins/core/.mcp.json" in built.output
    assert runner.invoke(app, ["commons", "check", "-p", str(target)]).exit_code == 0


# --- fetching and loading ------------------------------------------------------------------


def publish(made: Path, remote: Path) -> str:
    """Push the commons to a bare repo, tag it stable, and return the commit."""
    if not (made / ".git").exists():
        git(made, "init", "-q", "-b", "main")
        git(made, "remote", "add", "origin", str(remote))
    git(made, "add", "-A")
    git(made, "-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q", "-m", "release")
    git(made, "tag", "-f", "stable")
    git(made, "push", "-q", "-f", "origin", "main", "stable")
    return git(made, "rev-parse", "HEAD").strip()


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    bare = tmp_path / "remotes" / "agent-commons.git"
    bare.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main"], cwd=bare, check=True)
    return bare


async def test_resolve_and_fetch_follow_the_tag(made: Path, remote: Path, tmp_path: Path):
    first = publish(made, remote)
    assert await commons.resolve(str(remote), "stable") == first
    assert await commons.resolve(str(remote), first) == first
    root = await commons.fetch(str(remote), first, tmp_path / "cache")
    assert (root / "plugins/core/skills/hello/SKILL.md").is_file()
    assert commons.plugin_paths(root, ["core"]) == [root / "plugins/core"]

    skill = made / "plugins/core/skills/review/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: review\ndescription: Review a change.\n---\nReview it.\n")
    second = publish(made, remote)
    assert second != first
    assert await commons.resolve(str(remote), "stable") == second  # following the tag picks up the release
    newer = await commons.fetch(str(remote), second, tmp_path / "cache")
    assert (newer / "plugins/core/skills/review/SKILL.md").is_file()
    assert (root / "plugins/core/skills/hello/SKILL.md").is_file() and not (root / "plugins/core/skills/review").exists()

    with pytest.raises(commons.CommonsError, match="no tag or branch named 'nope'"):
        await commons.resolve(str(remote), "nope")
    with pytest.raises(commons.CommonsError, match="no built plugin named web"):
        commons.plugin_paths(newer, ["core", "web"])


def configure_commons(department: Path, remote: Path, plugins: list[str], agent_plugins: dict[str, list[str]] | None = None) -> None:
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["commons"] = {"url": str(remote), "ref": "stable", "plugins": plugins}
    (department / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    for agent, names in (agent_plugins or {}).items():
        soul = department / "agents" / agent / "soul.md"
        soul.write_text(soul.read_text().replace("\n---\n", f"\nplugins: [{', '.join(names)}]\n---\n", 1))


async def test_agents_get_the_commons_plugins(department: Path, made: Path, remote: Path):
    web = made / "plugins/web"
    write_json(web / "plugin.json", {"$schema": commons.PLUGIN_SCHEMA, "name": "web", "description": "Read web pages."})
    add_mcp(made, {"fetch": {"type": "stdio", "command": "uvx", "args": ["mcp-server-fetch==2025.4.7"]}}, plugin="web")
    assert commons.build(made)[1] == []
    publish(made, remote)
    configure_commons(department, remote, ["core"], {"developer": ["web"]})
    seen: dict[str, list[str]] = {}

    async def manager(request, call):
        seen["manager"] = [p.name for p in request.plugins]
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="developer", task="x")
            return "assigned"
        await call("update_plan", markdown="## Success criteria\n\n- [x] review: ok\n")
        await call("finish", status="done", summary="ok")
        return "done"

    async def developer(request, call):
        seen["developer"] = [p.name for p in request.plugins]
        assert (request.plugins[0] / "skills/hello/SKILL.md").is_file()
        assert json.loads((request.plugins[1] / ".mcp.json").read_text())["mcpServers"]["fetch"]["command"] == "uvx"
        return await call("finish_task", status="done", summary="ok")

    rt, _ = make_runtime(department, {"manager": manager, "developer": developer})
    stop = asyncio.Event()
    tasks = start(rt, stop)
    try:
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        async with asyncio.timeout(30):
            async for env in outbox(rt.backend.bus, rt.names, req, from_start=True):
                if is_final(env) or env.type == "task.blocked":
                    break
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert is_final(env), env
    assert seen == {"manager": ["core"], "developer": ["core", "web"]}


async def test_a_missing_plugin_fails_the_task_with_a_clear_reason(department: Path, made: Path, remote: Path):
    publish(made, remote)
    configure_commons(department, remote, ["core"], {"developer": ["browser"]})

    async def manager(request, call):
        if "A person sent a new request" in request.prompt:
            await call("assign_task", role="developer", task="x")
            return "assigned"
        await call("finish", status="blocked", summary=request.prompt.split("\n")[2])
        return "reported"

    async def developer(request, call):
        raise AssertionError("must not run without its plugins")

    rt, _ = make_runtime(department, {"manager": manager, "developer": developer})
    stop = asyncio.Event()
    tasks = start(rt, stop)
    try:
        req = await send_request(rt.backend.bus, rt.names, "manager", "x")
        async with asyncio.timeout(30):
            async for env in outbox(rt.backend.bus, rt.names, req, from_start=True):
                if is_final(env) or env.type == "task.blocked":
                    break
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert env.type == "task.blocked"
    assert "no built plugin named browser" in env.payload["summary"]


def test_validate_checks_the_commons(department: Path, made: Path, remote: Path):
    publish(made, remote)
    runner = CliRunner()
    configure_commons(department, remote, ["core"])
    ok = runner.invoke(app, ["validate", "-p", str(department)])
    assert ok.exit_code == 0 and "commons stable at" in ok.output, ok.output
    configure_commons(department, remote, ["core"], {"qa": ["browser"]})
    bad = runner.invoke(app, ["validate", "-p", str(department)])
    assert bad.exit_code == 1 and "agents/qa/soul.md plugins: the commons has no built plugin named browser" in bad.output


def test_plugins_without_a_commons_are_an_error(department: Path):
    soul = department / "agents/qa/soul.md"
    soul.write_text(soul.read_text().replace("\n---\n", "\nplugins: [browser]\n---\n", 1))
    result = CliRunner().invoke(app, ["validate", "-p", str(department)])
    assert result.exit_code == 1 and "lists plugins, but project.yaml has no commons" in result.output


def test_claude_grants_name_skills_and_mcp_servers(made: Path):
    add_mcp(made, {"page-reader": {"type": "stdio", "command": "uvx", "args": ["mcp-server-fetch==2026.11.4"]}})
    commons.build(made)
    # Names as Claude Code reports them: skill "core:hello", tool "mcp__plugin_core_page-reader__fetch".
    assert commons.claude_grants(made / "plugins/core") == (["core:hello"], ["mcp__plugin_core_page-reader"])

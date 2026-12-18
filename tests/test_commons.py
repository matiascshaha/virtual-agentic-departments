"""The commons: the Agent Plugins format, our rules, and Claude Code's generated files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from vdept.cli import app
from vdept.commons import authoring


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def add_mcp(root: Path, servers: dict, plugin: str = "hello") -> None:
    write_json(root / "plugins" / plugin / "mcp.json", {"$schema": authoring.MCP_SCHEMA, "mcpServers": servers})


def messages(problems) -> str:
    return "\n".join(str(p) for p in problems)


def test_init_builds_a_valid_commons(made: Path):
    assert authoring.check(made) == []
    market = json.loads((made / ".claude-plugin/marketplace.json").read_text())
    assert market["name"] == "agent-commons" and market["owner"] == {"name": "Matias"}
    assert market["plugins"] == [{"name": "hello", "source": "./plugins/hello", "description": "An example plugin: say hello."}]
    claude = json.loads((made / "plugins/hello/.claude-plugin/plugin.json").read_text())
    assert claude == {"name": "hello", "version": "0.1.0", "description": "An example plugin: say hello."}
    assert json.loads((made / "plugins/hello/.mcp.json").read_text()) == {"mcpServers": {}}


def test_claude_mcp_translation(made: Path):
    add_mcp(
        made,
        {
            "local": {"type": "stdio", "command": "./bin/server", "args": ["--data", "${PLUGIN_DATA}/db"], "env": {"MODE": "fast"}},
            "pinned": {"type": "stdio", "command": "uvx", "args": ["mcp-server-time==2026.11.4"], "cwd": "./work"},
            "remote": {"type": "streamable-http", "url": "https://mcp.example.com/mcp", "headers": {"X-Tenant": "acme"}},
            "legacy": {"type": "sse", "url": "http://localhost:8080/sse"},
        },
    )
    changed, problems = authoring.build(made)
    assert problems == [] and changed == ["plugins/hello/.mcp.json"]
    servers = json.loads((made / "plugins/hello/.mcp.json").read_text())["mcpServers"]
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
    assert authoring.check(made) == []


def test_check_finds_stale_generated_files(made: Path):
    manifest = json.loads((made / "plugins/hello/plugin.json").read_text())
    write_json(made / "plugins/hello/plugin.json", {**manifest, "version": "0.2.0"})
    assert "plugins/hello/.claude-plugin/plugin.json: out of date" in messages(authoring.check(made))
    authoring.build(made)
    assert authoring.check(made) == []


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
    assert expected in messages(authoring.check(made))


@pytest.mark.parametrize(
    "server",
    [
        {"type": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-everything@2025.7.1"]},
        {"type": "stdio", "command": "uvx", "args": ["mcp-server-time==2026.11.4"]},
        {"type": "stdio", "command": "uvx", "args": ["--from", "some-mcp==1.2.3", "some-mcp-server"]},
        {"type": "stdio", "command": "docker", "args": ["run", "-i", "--rm", "ghcr.io/x/mcp@sha256:" + "a" * 64]},
        {"type": "stdio", "command": "python3", "args": ["./server.py"], "env": {"LOG_LEVEL": "info"}},
    ],
)
def test_pinned_servers_pass(made: Path, server: dict):
    add_mcp(made, {"s": server})
    authoring.build(made)
    assert authoring.check(made) == []


def test_manifest_and_skill_rules(made: Path):
    write_json(made / "plugins/Bad_Name/plugin.json", {"$schema": authoring.PLUGIN_SCHEMA, "name": "Bad_Name", "description": "x"})
    write_json(
        made / "plugins/other/plugin.json",
        {"$schema": "https://example.com/x", "name": "wrong", "colour": "red", "author": {"handle": "x"}},
    )
    skill = made / "plugins/hello/skills/mismatch/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: something-else\n---\nDo it.\n")
    (made / "plugins/hello/skills/empty").mkdir()
    text = messages(authoring.check(made))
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
    before = (made / "plugins/hello/.mcp.json").read_text()
    changed, problems = authoring.build(made)
    assert changed == [] and problems
    assert (made / "plugins/hello/.mcp.json").read_text() == before


def test_cli_commands(tmp_path: Path):
    runner = CliRunner()
    target = tmp_path / "team-commons"
    result = runner.invoke(app, ["commons", "init", str(target), "--owner", "Team"])
    assert result.exit_code == 0, result.output
    assert runner.invoke(app, ["commons", "check", "-p", str(target)]).exit_code == 0
    add_mcp(target, {"s": {"type": "stdio", "command": "uvx", "args": ["mcp-server-time==2026.11.4"]}})
    failed = runner.invoke(app, ["commons", "check", "-p", str(target)])
    assert failed.exit_code == 1 and "out of date" in failed.output
    built = runner.invoke(app, ["commons", "build", "-p", str(target)])
    assert built.exit_code == 0 and "plugins/hello/.mcp.json" in built.output
    assert runner.invoke(app, ["commons", "check", "-p", str(target)]).exit_code == 0
